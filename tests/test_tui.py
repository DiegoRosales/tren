"""Unit tests for the TUI's pure text helpers.

`_parse_src` is the one piece of tui.py with no UI in it, and it has to read
*two* span spellings because two backends feed the IR: yosys writes
`line.col-line.col` attributes, slang --ast-json writes `line:col`. Both
reach the same field, so the parser is the seam where a mix-up turns into a
source pane pointing at a bogus file and line.

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from textual.command import CommandPalette
from textual.widgets import ListView, OptionList

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren.cache import IrCache  # noqa: E402
from tren.commands import command_prompt  # noqa: E402
from tren.config import Config  # noqa: E402
from tren.designfile import (  # noqa: E402
    DESIGN_SUFFIX,
    DesignDigest,
    design_file_root,
    load_manifest,
    read_design_file,
    write_design_file,
)
from tren.elaborate import elaborate  # noqa: E402
from tren.importer import add_sources, import_sources  # noqa: E402
from tren.ir import (
    BitLink,
    Cell,
    CellPin,
    Design,
    Endpoint,
    Instance,
    Net,
    NetConnectivity,
    Param,
    Port,
    Scope,
)
from tren.keys import COMMAND_EXCLUDED_ACTIONS, COMMANDS  # noqa: E402
from tren.manifest import Manifest  # noqa: E402
from tren.picker import PickerError  # noqa: E402
from tren.recent import RecentStore  # noqa: E402
from tren.syntax import line_start_states, tokenize_line  # noqa: E402
from tren.welcome import LaunchRequest  # noqa: E402
from tren.tui import (
    AddSourcesScreen,
    DesignFileScreen,
    SECTION_LOCAL_PARAMETERS,
    SECTION_PARAMETERS,
    SECTION_PORTS,
    SECTION_SIGNALS,
    SIGNAL_REG_COLOR,
    SIGNAL_WIRE_COLOR,
    DesignReloadScreen,
    PROJECT_MODIFIED_MARK,
    ResolveKeepScreen,
    SearchScreen,
    TopModuleScreen,
    TrenApp,
    TraceNode,
    _cell_row_label,
    _gutter_width,
    _net_slice,
    _normalise_positions,
    _parse_src,
    _pin_slice,
    _src_focus,
    _top_candidates,
    _window_start,
    build_signals_rows,
    default_signals_selection,
    load_design,
    net_leaf_label,
    port_leaf_label,
    port_type_name,
    signal_nets,
    signal_type_color,
    signals_port_head,
    signals_port_label,
    signals_section_of_key,
)


class SourceCommentRenderTests(unittest.TestCase):
    CODE_COLOR = "#7AB0D2"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lines = [
            "module top; // trailing",
            '  string s = "// not a comment";',
            "  /* block start",
            "     middle",
            "     block end */ logic x;",
            "  logic y; /* inline */",
            "endmodule",
        ]
        (self.root / "sample.sv").write_text(
            "\n".join(self.lines) + "\n", encoding="utf-8"
        )
        self.app = TrenApp(
            Design(top="top"), root=self.root, settings=Config()
        )
        self.app._code_color = self.CODE_COLOR
        self.app.line_numbers = False

    def _style_at(self, text, needle: str) -> str | None:
        start = text.plain.find(needle)
        self.assertNotEqual(start, -1, f"missing {needle!r} in the source pane")
        end = start + len(needle)
        for span in text.spans:
            if span.start <= start and end <= span.end:
                return str(span.style)
        return None

    def test_file_comments_keep_the_plain_text_unchanged(self) -> None:
        text = self.app._render_source(("sample.sv", 6, 6), None)
        self.assertEqual(
            text.plain.splitlines(),
            ["· sample.sv  lines 6-6", *self.lines],
        )

    def test_file_comment_spans_cover_only_comment_text(self) -> None:
        text = self.app._render_source(("sample.sv", 7, 7), None)
        code = self.CODE_COLOR
        self.assertEqual(self._style_at(text, "// trailing"), "dim white")
        self.assertEqual(self._style_at(text, "module top;"), code)
        self.assertEqual(self._style_at(text, "// not a comment"), code)
        self.assertEqual(self._style_at(text, "/* block start"), "dim white")
        self.assertEqual(self._style_at(text, "     middle"), "dim white")
        self.assertEqual(self._style_at(text, "/* inline */"), "dim white")
        self.assertEqual(self._style_at(text, "logic y;"), code)

    def test_block_comment_colours_every_line_in_the_block(self) -> None:
        text = self.app._render_source(("sample.sv", 7, 7), None)
        self.assertEqual(self._style_at(text, "     middle"), "dim white")
        self.assertEqual(self._style_at(text, "block end */"), "dim white")
        self.assertEqual(self._style_at(text, "logic x;"), self.CODE_COLOR)

    def test_focused_line_highlights_code_and_keeps_comments_gray(self) -> None:
        text = self.app._render_source(("sample.sv", 6, 6), None)
        self.assertEqual(self._style_at(text, "logic y;"), "bold #ffa62b")
        self.assertEqual(self._style_at(text, "/* inline */"), "dim white")

    def test_line_numbers_and_search_preview_keep_their_spans(self) -> None:
        self.app.line_numbers = True
        full = self.app._render_source(("sample.sv", 6, 6), None)
        self.assertIn("6 ", full.plain)
        self.assertEqual(self._style_at(full, "/* inline */"), "dim white")
        preview = self.app._render_source(
            ("sample.sv", 6, 6), None, offset=4, rows=2
        )
        self.assertIn("scroll to see earlier lines", preview.plain)
        self.assertEqual(
            self._style_at(preview, "block end */"), "dim white"
        )
        self.assertEqual(self._style_at(preview, "/* inline */"), "dim white")

    def test_inline_fixture_rtl_and_missing_file_fallback(self) -> None:
        scope = Scope(
            name="top",
            rtl=(
                "module top; // header",
                "  /* note */ logic x;",
            ),
            rtl_focus=(2, 2),
        )
        text = self.app._render_source(None, scope, offset=0, rows=10)
        self.assertEqual(
            text.plain.splitlines(),
            ["module top; // header", "  /* note */ logic x;"],
        )
        self.assertEqual(self._style_at(text, "// header"), "dim white")
        self.assertEqual(self._style_at(text, "/* note */"), "dim white")
        self.assertEqual(self._style_at(text, "logic x;"), "bold #ffa62b")
        fallback = self.app._render_source(
            ("missing.sv", 1, 1), scope, offset=0, rows=10
        )
        self.assertEqual(self._style_at(fallback, "/* note */"), "dim white")

    def test_multiline_instance_parameter_lines_are_highlighted(self) -> None:
        (self.root / "param.sv").write_text(
            "  leaf #(\n"
            "    .W(8)\n"
            "  ) u_leaf (\n"
            "    .a(a)\n"
            "  );\n"
            "  logic x;\n",
            encoding="utf-8",
        )
        text = self.app._render_source(("param.sv", 1, 5), None)
        self.assertEqual(self._style_at(text, "leaf #("), "bold #ffa62b")
        self.assertEqual(self._style_at(text, ".W(8)"), "bold #ffa62b")
        self.assertEqual(self._style_at(text, "u_leaf"), "bold #ffa62b")
        self.assertEqual(self._style_at(text, "logic x;"), self.CODE_COLOR)

    def test_states_cache_once_and_only_the_window_is_tokenized(self) -> None:
        with (
            mock.patch(
                "tren.tui.line_start_states", wraps=line_start_states
            ) as states,
            mock.patch("tren.tui.tokenize_line", wraps=tokenize_line) as lines,
        ):
            self.app._render_source(
                ("sample.sv", 1, 1), None, offset=0, rows=2
            )
            self.assertEqual(states.call_count, 1)
            self.assertEqual(lines.call_count, 2)
            self.app._render_source(
                ("sample.sv", 6, 6), None, offset=4, rows=2
            )
            self.assertEqual(states.call_count, 1)
            self.assertEqual(lines.call_count, 4)


class ProjectStateTests(unittest.TestCase):
    def test_project_is_none_without_a_manifest(self) -> None:
        app = TrenApp(Design(top="top"), settings=Config())
        self.assertIsNone(app.project)

    def test_project_carries_the_manifest_and_paths(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        app = TrenApp(
            design,
            root=Path("/project"),
            settings=Config(),
            manifest=manifest,
            design_path=Path("/project/design.tren.toml"),
            cache=Path("/project/.cache"),
        )
        self.assertIsNotNone(app.project)
        assert app.project is not None
        self.assertIs(app.project.design, design)
        self.assertIs(app.project.manifest, manifest)
        self.assertEqual(app.project.root, Path("/project"))
        self.assertEqual(
            app.project.design_path, Path("/project/design.tren.toml")
        )
        self.assertEqual(app.project.cache, Path("/project/.cache"))

    def test_cache_defaults_from_the_config(self) -> None:
        app = TrenApp(
            Design(top="top"),
            settings=Config(cache_dir="config-cache"),
            manifest=Manifest(),
        )
        assert app.project is not None
        self.assertEqual(app.project.cache, Path("config-cache"))
        self.assertIsNone(app.project.design_path)

    def test_setting_design_updates_the_project(self) -> None:
        first = Design(top="first")
        second = Design(top="second")
        app = TrenApp(first, settings=Config(), manifest=Manifest())
        app.design = second
        self.assertIs(app.design, second)
        assert app.project is not None
        self.assertIs(app.project.design, second)

    def test_setting_design_without_a_project(self) -> None:
        app = TrenApp(Design(top="first"), settings=Config())
        second = Design(top="second")
        app.design = second
        self.assertIs(app.design, second)
        self.assertIsNone(app.project)


class ParseSrcYosysSpanTests(unittest.TestCase):
    """yosys attribute spelling: file:line.col[-line.col]."""

    def test_single_line_span(self) -> None:
        self.assertEqual(_parse_src("tests/rtl/demo.sv:77.14-77.65"), ("tests/rtl/demo.sv", 77, 77))

    def test_multi_line_span_keeps_both_ends(self) -> None:
        self.assertEqual(_parse_src("tests/rtl/demo.sv:21.1-35.10"), ("tests/rtl/demo.sv", 21, 35))

    def test_net_declaration_span(self) -> None:
        # net x in the demo: `logic [W-1:0] x, y, rd, r0;`
        self.assertEqual(_parse_src("tests/rtl/demo.sv:50.17-50.18"), ("tests/rtl/demo.sv", 50, 50))


class ParseSrcSlangSpanTests(unittest.TestCase):
    """slang --ast-json spelling: file:line:col -- the trailing field is a
    COLUMN. Read as a yosys span it yields the column as the line and leaves
    the line glued to the file name ('tests/rtl/demo.sv:46', 25)."""

    def test_port_declaration(self) -> None:
        self.assertEqual(_parse_src("tests/rtl/demo.sv:46:25"), ("tests/rtl/demo.sv", 46, 46))

    def test_generate_scope(self) -> None:
        # generate scopes carry a slang src too -- same trap, different node
        self.assertEqual(_parse_src("tests/rtl/demo.sv:58:42"), ("tests/rtl/demo.sv", 58, 58))

    def test_column_is_not_mistaken_for_the_line(self) -> None:
        file, lo, hi = _parse_src("tests/rtl/demo.sv:46:25")
        self.assertEqual(file, "tests/rtl/demo.sv")
        self.assertNotEqual(lo, 25)


class ParseSrcEdgeTests(unittest.TestCase):
    def test_bare_line_has_no_column_to_strip(self) -> None:
        self.assertEqual(_parse_src("tests/rtl/demo.sv:12"), ("tests/rtl/demo.sv", 12, 12))

    def test_absolute_path_with_directories(self) -> None:
        self.assertEqual(_parse_src("/a/b/c.sv:9:3"), ("/a/b/c.sv", 9, 9))

    def test_missing_and_malformed_return_none(self) -> None:
        for src in (None, "", "garbage", "tests/rtl/demo.sv", "tests/rtl/demo.sv:x.y"):
            with self.subTest(src=src):
                self.assertIsNone(_parse_src(src))


class PortLeafLabelTests(unittest.TestCase):
    """'port <dir> <type> <name>'; the type carries the declared range."""

    def test_input_port(self) -> None:
        port = Port(name="a", direction="in", width=32, type="logic [31:0]")
        self.assertEqual(port_leaf_label(port), "port in    logic [31:0] a")

    def test_output_port(self) -> None:
        port = Port(name="result", direction="out", width=32, type="logic [31:0]")
        self.assertEqual(port_leaf_label(port), "port out   logic [31:0] result")

    def test_inout_port(self) -> None:
        port = Port(name="sda", direction="inout", width=8, type="logic [7:0]")
        self.assertEqual(port_leaf_label(port), "port inout logic [7:0] sda")

    def test_every_direction_starts_the_type_at_one_column(self) -> None:
        labels = [
            port_leaf_label(
                Port(name="n", direction=direction, width=4, type="logic [3:0]")
            )
            for direction in ("in", "out", "inout")
        ]
        self.assertEqual(
            {label.index("logic") for label in labels}, {len("port ") + 6}
        )

    def test_scalar_port_type_reads_without_a_range(self) -> None:
        port = Port(name="clk", direction="in", width=1, type="logic")
        self.assertEqual(port_leaf_label(port), "port in    logic clk")

    def test_a_port_without_a_type_falls_back_to_its_range(self) -> None:
        port = Port(name="mode", direction="in", width=2)
        self.assertEqual(port_leaf_label(port), "port in    mode[1:0]")


class NetLeafLabelTests(unittest.TestCase):
    """'<type> <name>' - a net row reads as the declaration."""

    def test_multi_bit_net(self) -> None:
        net = Net(name="x", width=32, type="logic [31:0]")
        self.assertEqual(net_leaf_label(net), "logic [31:0] x")

    def test_scalar_net(self) -> None:
        self.assertEqual(
            net_leaf_label(Net(name="we", width=1, type="wire")), "wire we"
        )

    def test_a_net_without_a_type_falls_back_to_the_marker(self) -> None:
        self.assertEqual(net_leaf_label(Net(name="x", width=32)), "net x[31:0]")


class DeclaredRangeLabelTests(unittest.TestCase):
    """The slang overlay carries the range the source writes.

    The width alone spells every range [width-1:0], which is wrong for a
    descending range that does not end at 0 and for an ascending one.
    """

    def test_declared_range_rides_in_the_type(self) -> None:
        port = Port(
            name="down", direction="in", width=7, range="[7:1]", type="logic [7:1]"
        )
        self.assertEqual(port_leaf_label(port), "port in    logic [7:1] down")

    def test_ascending_range(self) -> None:
        self.assertEqual(
            net_leaf_label(Net(name="up", width=8, range="[0:7]", type="logic [0:7]")),
            "logic [0:7] up",
        )

    def test_a_one_bit_vector_keeps_its_range(self) -> None:
        # 'logic [0:0] v' is a vector, not a scalar: the source says so.
        port = Port(
            name="v", direction="out", width=1, range="[0:0]", type="logic [0:0]"
        )
        self.assertEqual(port_leaf_label(port), "port out   logic [0:0] v")

    def test_without_the_overlay_the_width_still_spells_it(self) -> None:
        self.assertEqual(
            net_leaf_label(Net(name="n", width=4, range=None)), "net n[3:0]"
        )


class NetSliceTests(unittest.TestCase):
    """The bit select a parent connection touches on its net.

    yosys lists net bits LSB first and the right bound of a declared range
    is that LSB, so the select reads back in the declared direction.
    """

    def test_descending_net(self) -> None:
        net = Net(name="o", width=64, range="[63:0]")
        self.assertEqual(_net_slice(net, [0, 1]), "[1:0]")

    def test_ascending_net_keeps_the_declared_direction(self) -> None:
        net = Net(name="up", width=8, range="[0:7]")
        self.assertEqual(_net_slice(net, [0, 1, 2, 3]), "[4:7]")

    def test_one_bit_reads_as_a_select(self) -> None:
        net = Net(name="nd", width=8, range="[15:8]")
        self.assertEqual(_net_slice(net, [2]), "[10]")

    def test_a_scalar_has_no_select(self) -> None:
        self.assertEqual(_net_slice(Net(name="we", width=1), [0]), "")


class CellRowLabelTests(unittest.TestCase):
    """A netlist cell row reads as its type, pin and source line."""

    def test_type_pin_and_source_line(self) -> None:
        cell = Cell(name="$xor$...", type="$xor", src="tests/rtl/demo.sv:64.18-64.24")
        self.assertEqual(_cell_row_label(cell, cell.name, "Y"), "$xor.Y  demo.sv:64")

    def test_an_internal_cell_leads_with_the_net_it_sits_on(self) -> None:
        cell = Cell(name="$xor$...", type="$xor", src="tests/rtl/demo.sv:64.18-64.24")
        self.assertEqual(
            _cell_row_label(cell, cell.name, "Y", "alu_result"),
            "alu_result  $xor.Y  demo.sv:64",
        )

    def test_without_metadata_keeps_the_cell_name(self) -> None:
        self.assertEqual(_cell_row_label(None, "u_sram", "rdata"), "u_sram.rdata")

    def test_an_unresolved_instance_reads_by_cell_name(self) -> None:
        cell = Cell(name="mix_fifo", type="axis_fifo", src="hw/fifo.sv:173.1-190.2")
        self.assertEqual(
            _cell_row_label(cell, "mix_fifo", "m_axis_tvalid"),
            "mix_fifo.m_axis_tvalid  fifo.sv:173",
        )

    def test_a_multi_span_cell_keeps_its_first_expression(self) -> None:
        cell = Cell(
            name="$pmux$...",
            type="$pmux",
            src=(
                "tests/rtl/demo.sv:30.31-30.31"
                "|tests/rtl/demo.sv:28.12-33.12"
            ),
        )
        self.assertEqual(_cell_row_label(cell, cell.name, "Y"), "$pmux.Y  demo.sv:30")

    def test_src_focus_reads_the_first_span(self) -> None:
        self.assertEqual(
            _src_focus("tests/rtl/demo.sv:30.31-30.31|tests/rtl/demo.sv:28.12-33.12"),
            ("tests/rtl/demo.sv", 30, 30),
        )


class PinSliceTests(unittest.TestCase):
    """The pin-side select a net covers on a cell connection."""

    def test_a_full_pin_has_no_select(self) -> None:
        pin = CellPin(name="A", direction="in", width=32)
        self.assertEqual(_pin_slice(pin, list(range(32))), "")

    def test_part_of_a_wide_pin_keeps_its_bits(self) -> None:
        pin = CellPin(name="B", direction="in", width=96)
        self.assertEqual(_pin_slice(pin, list(range(64, 96))), "[95:64]")

    def test_one_bit(self) -> None:
        pin = CellPin(name="S", direction="in", width=3)
        self.assertEqual(_pin_slice(pin, [2]), "[2]")


class CellPinSliceTests(unittest.TestCase):
    """A sliced trace keeps the child net positions through a cell pin."""

    def test_pin_net_positions_survive_a_sliced_trace(self) -> None:
        stage = Net(
            name="stage", width=16, bits=tuple(range(16)), range="[15:0]"
        )
        tap = Net(
            name="tap", width=16, bits=tuple(range(100, 116)), range="[15:0]"
        )
        cell = Cell(
            name="$and",
            pins=(
                CellPin("A", direction="in", width=8),
                CellPin("Y", direction="out", width=8),
            ),
        )
        scope = Scope(
            name="top",
            module="top",
            nets=(stage, tap),
            cells=(cell,),
        )
        stage_bits = tuple(
            BitLink(
                position=position,
                loads=(Endpoint("$and", "A", position - 8),)
                if 8 <= position < 16
                else (),
            )
            for position in range(16)
        )
        tap_bits = tuple(
            BitLink(
                position=position,
                drivers=(Endpoint("$and", "Y", position - 8),)
                if 8 <= position < 16
                else (),
            )
            for position in range(16)
        )
        design = Design(
            top="top",
            scopes=(scope,),
            connectivity=(
                NetConnectivity(net="stage", scope="top", bits=stage_bits),
                NetConnectivity(net="tap", scope="top", bits=tap_bits),
            ),
        )
        app = TrenApp(design)
        node = TraceNode("top", "stage", None, positions=tuple(range(8, 16)))
        app._trace_dir = "loads"
        rows = app._trace_rows_of(node)
        cell_row = next(row for row in rows if row["kind"] == "cell")
        self.assertEqual(
            [
                (pin, positions)
                for _name, pin, _label, positions in cell_row["pins"]
            ],
            [("tap", tuple(range(8, 16)))],
        )
        self.assertIsNone(_normalise_positions(scope, "stage", tuple(range(16))))
        self.assertEqual(
            _normalise_positions(scope, "tap", tuple(range(8, 16))),
            tuple(range(8, 16)),
        )


class ModuleVariantTraceTests(unittest.TestCase):
    """Each module variant keeps its own connectivity entry."""

    def test_trace_reads_the_scope_variant_not_the_first_key(self) -> None:
        small = Scope(
            name="top.u_small",
            module="pipe",
            module_key="pipe#small",
            nets=(Net(name="stage", width=1, bits=(1,)),),
            cells=(Cell(name="$dff_small"),),
        )
        large = Scope(
            name="top.u_large",
            module="pipe",
            module_key="pipe#large",
            nets=(Net(name="stage", width=1, bits=(1,)),),
            cells=(Cell(name="$dff_large"),),
        )
        design = Design(
            top="top",
            scopes=(small, large),
            connectivity=(
                NetConnectivity(
                    net="stage",
                    scope="pipe",
                    module_key="pipe#small",
                    bits=(
                        BitLink(
                            position=0,
                            drivers=(Endpoint("$dff_small", "Q", 0),),
                        ),
                    ),
                ),
                NetConnectivity(
                    net="stage",
                    scope="pipe",
                    module_key="pipe#large",
                    bits=(
                        BitLink(
                            position=0,
                            drivers=(Endpoint("$dff_large", "Q", 0),),
                        ),
                    ),
                ),
            ),
        )
        app = TrenApp(design)
        app._trace_dir = "drivers"
        for scope_path, cell in (
            ("top.u_small", "$dff_small"),
            ("top.u_large", "$dff_large"),
        ):
            rows = app._trace_rows_of(TraceNode(scope_path, "stage", None))
            self.assertEqual([row["cell"] for row in rows], [cell])


class GutterWidthTests(unittest.TestCase):
    """The line-number column is sized for the whole file.

    A column that follows the visible window would jump between one and two
    digits while the source scrolls.
    """

    def test_single_digit_file(self) -> None:
        self.assertEqual(_gutter_width(9), 1)

    def test_two_digit_file(self) -> None:
        self.assertEqual(_gutter_width(99), 2)

    def test_three_digit_file(self) -> None:
        self.assertEqual(_gutter_width(100), 3)

    def test_an_empty_file_still_gets_one_column(self) -> None:
        self.assertEqual(_gutter_width(0), 1)


class SourceFileDecodeTests(unittest.TestCase):
    """The source pane reads files that are not UTF-8.

    Vivado ships IP sources with a Windows-1252 quote in a comment. A
    decode error there must not stop the pane.
    """

    def test_a_windows_1252_byte_does_not_stop_the_pane(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ip.v").write_bytes(b"// don\x92t edit\nwire x;\n")
            app = TrenApp(Design(top="top"), root=root)
            self.assertEqual(
                app._file_lines("ip.v"), ["// don\ufffdt edit", "wire x;"]
            )


class SearchWindowStartTests(unittest.TestCase):
    """Committed search: the first row of the sliding match window.

    The finder materialises MAX_ROWS rows at once; n/N always keep the cursor
    visible, so the window start is the cursor centred and clamped to the
    list. A list that fits needs no window.
    """

    def test_a_list_that_fits_has_no_window(self) -> None:
        self.assertEqual(_window_start(5, 200, 200), 0)
        self.assertEqual(_window_start(5, 9, 200), 0)

    def test_cursor_centred_when_the_list_is_longer(self) -> None:
        # 200 // 2 = 100 rows above the cursor, so the window opens at 300-100
        self.assertEqual(_window_start(300, 500, 200), 200)

    def test_window_clamped_at_the_top(self) -> None:
        self.assertEqual(_window_start(0, 500, 200), 0)
        self.assertEqual(_window_start(99, 500, 200), 0)

    def test_window_clamped_at_the_tail(self) -> None:
        self.assertEqual(_window_start(499, 500, 200), 300)
        self.assertEqual(_window_start(400, 500, 200), 300)

    def test_even_window_window_rounds_down(self) -> None:
        # 200 // 2 = 100 rows above; the cursor sits just past the middle
        self.assertEqual(_window_start(299, 400, 200), 199)


class SignalsRowModelTests(unittest.TestCase):
    """Pure row model for the Signals pane."""

    @staticmethod
    def _scope() -> Scope:
        return Scope(
            name="top",
            module="top",
            params=(
                Param(name="W", value="32'd32", default="8", type="int"),
                Param(
                    name="OP",
                    value="4'b11",
                    kind="localparam",
                    type="logic [3:0]",
                ),
            ),
            ports=(
                Port(name="a", direction="in", width=8),
                Port(name="y", direction="out", width=8),
            ),
            nets=(
                Net(name="a", width=8),
                Net(name="x", width=8),
                Net(name="y", width=8),
            ),
        )

    def test_sections_headers_counts_and_port_filtering(self) -> None:
        rows = build_signals_rows(self._scope(), set())
        self.assertEqual(
            [(row.kind, row.section, row.key) for row in rows],
            [
                ("header", SECTION_PARAMETERS, ("header", SECTION_PARAMETERS)),
                ("parameter", SECTION_PARAMETERS, ("parameter", "W")),
                (
                    "header",
                    SECTION_LOCAL_PARAMETERS,
                    ("header", SECTION_LOCAL_PARAMETERS),
                ),
                (
                    "parameter",
                    SECTION_LOCAL_PARAMETERS,
                    ("localparam", "OP"),
                ),
                ("header", SECTION_PORTS, ("header", SECTION_PORTS)),
                ("port", SECTION_PORTS, ("port", "a")),
                ("port", SECTION_PORTS, ("port", "y")),
                ("header", SECTION_SIGNALS, ("header", SECTION_SIGNALS)),
                ("signal", SECTION_SIGNALS, ("net", "x")),
            ],
        )
        headers = {row.section: row for row in rows if row.kind == "header"}
        self.assertEqual(headers[SECTION_PARAMETERS].count, 1)
        self.assertEqual(headers[SECTION_LOCAL_PARAMETERS].count, 1)
        self.assertEqual(headers[SECTION_PORTS].count, 2)
        self.assertEqual(headers[SECTION_SIGNALS].count, 1)
        params = {
            row.key: row.param for row in rows if row.kind == "parameter"
        }
        self.assertEqual(params[("parameter", "W")].type, "int")
        self.assertEqual(params[("localparam", "OP")].type, "logic [3:0]")
        self.assertEqual(
            [net.name for net in signal_nets(self._scope())], ["x"]
        )

    def test_empty_sections_show_headers_and_none(self) -> None:
        rows = build_signals_rows(Scope(name="top", module="top"), set())
        self.assertEqual(
            [(row.section, row.kind) for row in rows],
            [
                (SECTION_PARAMETERS, "header"),
                (SECTION_PARAMETERS, "empty"),
                (SECTION_LOCAL_PARAMETERS, "header"),
                (SECTION_LOCAL_PARAMETERS, "empty"),
                (SECTION_PORTS, "header"),
                (SECTION_PORTS, "empty"),
                (SECTION_SIGNALS, "header"),
                (SECTION_SIGNALS, "empty"),
            ],
        )
        self.assertTrue(
            all(row.count == 0 for row in rows if row.kind == "header")
        )

    def test_collapsed_section_keeps_header_and_hides_rows(self) -> None:
        rows = build_signals_rows(self._scope(), {SECTION_PORTS})
        self.assertFalse(
            any(row.kind == "port" for row in rows), rows
        )
        ports_header = next(
            row
            for row in rows
            if row.kind == "header" and row.section == SECTION_PORTS
        )
        self.assertEqual(ports_header.count, 2)
        rows = build_signals_rows(
            Scope(name="top", module="top"),
            {SECTION_SIGNALS},
        )
        self.assertFalse(
            any(row.section == SECTION_SIGNALS and row.kind == "empty"
                for row in rows),
            rows,
        )

    def test_default_selection_prefers_visible_port_then_signal(self) -> None:
        scope = self._scope()
        self.assertEqual(
            default_signals_selection(scope, set()), ("port", "a")
        )
        self.assertEqual(
            default_signals_selection(scope, {SECTION_PORTS}),
            ("header", SECTION_PORTS),
        )
        no_ports = Scope(
            name="top", module="top", nets=(Net(name="x", width=8),)
        )
        self.assertEqual(
            default_signals_selection(no_ports, set()), ("net", "x")
        )
        self.assertEqual(
            default_signals_selection(no_ports, {SECTION_SIGNALS}),
            ("header", SECTION_SIGNALS),
        )
        empty = Scope(name="top", module="top")
        self.assertEqual(
            default_signals_selection(empty, set()),
            ("header", SECTION_PARAMETERS),
        )

    def test_selection_section_mapping(self) -> None:
        self.assertEqual(
            signals_section_of_key(("port", "a")), SECTION_PORTS
        )
        self.assertEqual(
            signals_section_of_key(("net", "x")), SECTION_SIGNALS
        )
        self.assertEqual(
            signals_section_of_key(("parameter", "W")), SECTION_PARAMETERS
        )
        self.assertEqual(
            signals_section_of_key(("localparam", "OP")),
            SECTION_LOCAL_PARAMETERS,
        )
        self.assertEqual(
            signals_section_of_key(("header", "signals")), "signals"
        )

    def test_port_row_label_format(self) -> None:
        self.assertEqual(
            signals_port_label(
                Port(
                    name="down",
                    direction="in",
                    width=7,
                    range="[7:1]",
                    type="logic [7:1]",
                )
            ),
            "in [7:1] down (logic)",
        )
        self.assertEqual(
            signals_port_label(
                Port(
                    name="y",
                    direction="out",
                    width=8,
                    type="logic [7:0]",
                )
            ),
            "out [7:0] y (logic)",
        )
        self.assertEqual(
            signals_port_label(
                Port(name="sc", direction="in", width=1, type="logic")
            ),
            "in sc (logic)",
        )
        self.assertEqual(
            signals_port_label(Port(name="din", direction="unknown", width=8)),
            "unknown [7:0] din",
        )
        self.assertEqual(port_type_name("logic [7:0]"), "logic")
        self.assertEqual(port_type_name("logic [3:0][7:0]"), "logic")
        self.assertEqual(port_type_name("int"), "int")
        self.assertIsNone(port_type_name(None))
        self.assertEqual(
            signals_port_head(
                Port(name="a", direction="in", width=8, range="[7:1]")
            ),
            "in [7:1] a",
        )

    def test_signal_type_color_distinguishes_wire_and_reg(self) -> None:
        self.assertEqual(
            signal_type_color(Net(name="w", width=8, type="wire [7:0]")),
            SIGNAL_WIRE_COLOR,
        )
        self.assertEqual(
            signal_type_color(Net(name="r", width=8, type="reg [7:0]")),
            SIGNAL_REG_COLOR,
        )
        self.assertEqual(
            signal_type_color(
                Net(name="l", width=8, type="logic [7:0]"), "#123456"
            ),
            "#123456",
        )
        self.assertNotEqual(SIGNAL_WIRE_COLOR, SIGNAL_REG_COLOR)


class SignalsPaneTests(unittest.IsolatedAsyncioTestCase):
    """Signals pane behavior through the app: reset, collapse, safety."""

    @staticmethod
    def _design() -> Design:
        top = Scope(
            name="top",
            module="top",
            params=(Param(name="W", value="8"),),
            ports=(
                Port(name="a", direction="in", width=8),
                Port(name="b", direction="in", width=8),
                Port(name="c", direction="out", width=8),
            ),
            nets=(Net(name="x", width=8), Net(name="y", width=8)),
            instances=(Instance(name="u_core", module="core"),),
        )
        core = Scope(
            name="top.u_core",
            module="core",
            ports=(Port(name="d", direction="in", width=8),),
            nets=(Net(name="q", width=8), Net(name="d", width=8)),
        )
        return Design(top="top", scopes=(top, core))

    async def test_scope_change_resets_selection_and_yank_stays_safe(self) -> None:
        app = TrenApp(
            self._design(), settings=Config(yank_provider="osc52")
        )
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            self.assertEqual(app.active, "ports")
            self.assertEqual(app._signals_selection, ("port", "a"))
            app._signals_selection = ("port", "c")
            app._render_panes()
            await pilot.press("y")
            self.assertEqual(app.yanked[-1], "top.c")

            self.assertTrue(app._select_path("top.u_core"))
            await pilot.pause()
            self.assertEqual(app._signals_selection, ("port", "d"))
            yanked = len(app.yanked)
            await pilot.press("y")
            self.assertEqual(len(app.yanked), yanked + 1)
            self.assertEqual(app.yanked[-1], "top.u_core.d")

            app._signals_selection = ("port", "gone")
            app._render_panes()
            self.assertEqual(app._signals_selection, ("header", SECTION_PORTS))
            yanked = len(app.yanked)
            await pilot.press("y")
            self.assertEqual(len(app.yanked), yanked)

    async def test_collapse_state_is_shared_and_selection_goes_to_header(self) -> None:
        app = TrenApp(
            self._design(), settings=Config(yank_provider="osc52")
        )
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            self.assertEqual(app._signals_selection, ("port", "a"))
            await pilot.press("h")
            self.assertEqual(app._signals_selection, ("header", SECTION_PORTS))
            self.assertIn(SECTION_PORTS, app._signals_collapsed)
            self.assertIsNone(app._signals_row(("port", "a")))
            yanked = len(app.yanked)
            await pilot.press("y")
            self.assertEqual(len(app.yanked), yanked)
            self.assertEqual(app.yanked, [])

            self.assertTrue(app._select_path("top.u_core"))
            await pilot.pause()
            self.assertEqual(app.active, "ports")
            self.assertEqual(app._signals_selection, ("header", SECTION_PORTS))
            await pilot.press("right")
            self.assertNotIn(SECTION_PORTS, app._signals_collapsed)
            self.assertEqual(app._signals_selection, ("header", SECTION_PORTS))
            await pilot.press("j")
            self.assertEqual(app._signals_selection, ("port", "d"))
            await pilot.press("left")
            self.assertEqual(app._signals_selection, ("header", SECTION_PORTS))
            await pilot.press("enter")
            self.assertNotIn(SECTION_PORTS, app._signals_collapsed)

            app._signals_selection = ("header", SECTION_SIGNALS)
            app._render_panes()
            await pilot.press("enter")
            self.assertIn(SECTION_SIGNALS, app._signals_collapsed)
            self.assertTrue(app._select_path("top"))
            await pilot.pause()
            self.assertIn(SECTION_SIGNALS, app._signals_collapsed)
            self.assertIsNone(app._signals_row(("net", "x")))

    async def test_non_traceable_rows_do_not_fall_back_to_tree_actions(self) -> None:
        app = TrenApp(
            self._design(), settings=Config(yank_provider="osc52")
        )
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top", "x"))
            await pilot.press("3")
            app._signals_selection = ("header", SECTION_PARAMETERS)
            app._render_panes()
            self.assertIsNone(app._selection_net())
            await pilot.press("d")
            self.assertFalse(app._trace_open)
            yanked = len(app.yanked)
            await pilot.press("y")
            self.assertEqual(len(app.yanked), yanked)
            focus_before = app._focus
            await pilot.press("enter")
            self.assertIn(SECTION_PARAMETERS, app._signals_collapsed)
            await pilot.press("enter")
            self.assertNotIn(SECTION_PARAMETERS, app._signals_collapsed)
            self.assertEqual(app._focus, focus_before)
            app.editor_target = "unchanged"
            await pilot.press("e")
            self.assertEqual(app.editor_target, "unchanged")

            app._signals_selection = ("parameter", "W")
            app._render_panes()
            self.assertIsNone(app._selection_net())
            await pilot.press("y")
            self.assertEqual(len(app.yanked), yanked)
            await pilot.press("e")
            self.assertEqual(app.editor_target, "unchanged")

    async def test_unknown_direction_and_blackbox_sections(self) -> None:
        scope = Scope(
            name="u_ip",
            module="ip",
            blackbox=True,
            unresolved=True,
            ports=(Port(name="din", direction="unknown", width=8),),
        )
        app = TrenApp(
            Design(top="u_ip", scopes=(scope,)), settings=Config()
        )
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.press("3")
            await pilot.pause()
            text = str(app.query_one("#ports").content)
            self.assertIn("BLACK BOX", text)
            self.assertIn("Local Parameters (0)", text)
            self.assertIn("Ports (1)", text)
            self.assertIn("Signals (0)", text)
            self.assertIn("(none)", text)
            self.assertIn("unknown [7:0] din", text)

    async def test_parameter_types_local_params_ports_and_signal_colors(self) -> None:
        scope = Scope(
            name="top",
            module="top",
            params=(
                Param(
                    name="W",
                    value="32'd32",
                    default="8",
                    type="int",
                ),
                Param(
                    name="OP",
                    value="4'b11",
                    default="3",
                    kind="localparam",
                    type="logic [3:0]",
                ),
            ),
            ports=(
                Port(
                    name="a",
                    direction="in",
                    width=7,
                    range="[7:1]",
                    type="logic [7:1]",
                ),
            ),
            nets=(
                Net(name="w0", width=8, type="wire [7:0]"),
                Net(name="r0", width=8, type="reg [7:0]"),
                Net(name="l0", width=8, type="logic [7:0]"),
            ),
        )
        app = TrenApp(
            Design(top="top", scopes=(scope,)), settings=Config()
        )
        async with app.run_test(size=(80, 20)) as pilot:
            await pilot.press("3")
            await pilot.pause()
            widget = app.query_one("#ports")
            text = str(widget.content)
            self.assertIn("Parameters (1)", text)
            self.assertIn("Local Parameters (1)", text)
            self.assertIn("W = 32'd32 (int)", text)
            self.assertIn("OP = 4'b11 (logic [3:0])", text)
            self.assertIn("in [7:1] a (logic)", text)
            self.assertNotIn("(logic [7:1])", text)

            app._signals_selection = ("localparam", "OP")
            app._render_panes()
            await pilot.press("h")
            self.assertIn(SECTION_LOCAL_PARAMETERS, app._signals_collapsed)
            self.assertEqual(
                app._signals_selection,
                ("header", SECTION_LOCAL_PARAMETERS),
            )
            self.assertIsNone(app._signals_row(("localparam", "OP")))
            await pilot.press("l")
            self.assertNotIn(SECTION_LOCAL_PARAMETERS, app._signals_collapsed)
            self.assertIsNotNone(app._signals_row(("localparam", "OP")))
            app._signals_selection = ("port", "a")
            app._render_panes()

            plain = str(widget.content)
            spans = widget.content.spans

            def style_of(needle: str) -> str:
                start = plain.index(needle)
                for span in spans:
                    if span.start <= start < span.end:
                        return str(span.style)
                return ""

            self.assertEqual(style_of("w0"), SIGNAL_WIRE_COLOR)
            self.assertEqual(style_of("r0"), SIGNAL_REG_COLOR)
            self.assertNotEqual(style_of("w0"), style_of("r0"))
            self.assertIn("italic", style_of("(logic)"))

    async def test_selecting_parameters_highlights_declarations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "p.sv").write_text(
                "module top;\n"
                "  parameter int W = 8;\n"
                "  localparam logic [3:0] OP = 3;\n"
                "endmodule\n"
            )
            scope = Scope(
                name="top",
                module="top",
                src="p.sv:1",
                params=(
                    Param(name="W", value="8", type="int", src="p.sv:2"),
                    Param(
                        name="OP",
                        value="3",
                        kind="localparam",
                        type="logic [3:0]",
                        src="p.sv:3",
                    ),
                ),
            )
            app = TrenApp(
                Design(top="top", scopes=(scope,)), root=root, settings=Config()
            )
            async with app.run_test(size=(80, 20)) as pilot:
                await pilot.press("3")
                await pilot.pause()
                await pilot.press("j")
                await pilot.pause()
                self.assertEqual(app._signals_selection, ("parameter", "W"))
                self.assertEqual(app._focus, ("p.sv", 2, 2))
                await pilot.press("j")
                await pilot.press("j")
                await pilot.pause()
                self.assertEqual(app._signals_selection, ("localparam", "OP"))
                self.assertEqual(app._focus, ("p.sv", 3, 3))
                source = app.query_one("#source")
                content = str(source.content)
                self.assertIn("localparam logic [3:0] OP = 3;", content)

    async def test_scroll_window_keeps_the_selected_row_visible(self) -> None:
        ports = tuple(
            Port(name=f"p{i}", direction="in", width=8) for i in range(12)
        )
        top = Scope(
            name="top",
            module="top",
            ports=ports,
            nets=tuple(Net(name=f"n{i}", width=8) for i in range(12)),
        )
        app = TrenApp(Design(top="top", scopes=(top,)), settings=Config())
        async with app.run_test(size=(60, 9)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            for _ in range(8):
                await pilot.press("pagedown")
            await pilot.pause()
            self.assertGreater(app._signals_scroll, 0)
            text = str(app.query_one("#ports").content)
            selected = app._signals_selection
            self.assertIsNotNone(selected)
            self.assertEqual(selected, ("net", "n11"))
            self.assertIn("n11", text)
            self.assertNotIn("Parameters (0)", text)


class UnresolvedHierarchyTests(unittest.IsolatedAsyncioTestCase):
    async def test_unresolved_scope_is_visible_with_error_style(self) -> None:
        top = Scope(
            name="top",
            module="top",
            instances=(
                Instance(name="u_ram", module="ram_model", blackbox=True),
            ),
        )
        missing = Scope(
            name="top.u_ram",
            module="ram_model",
            blackbox=True,
            unresolved=True,
        )
        app = TrenApp(Design(top="top", scopes=(top, missing)), settings=Config())

        async with app.run_test() as pilot:
            await pilot.pause()
            node = next(
                node
                for node in app._visible()
                if node.data
                and node.data.get("scope") is not None
                and node.data["scope"].unresolved
            )

        self.assertEqual(node.label.plain, "u_ram/!")
        self.assertEqual(app._node_kind(node), "unresolved")
        self.assertTrue(app._row_colors["unresolved"])


class DesignSwapTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _design(port_name: str, width: int = 8, top: str = "top") -> Design:
        return Design(
            top=top,
            scopes=(
                Scope(
                    name=top,
                    module=top,
                    instances=(Instance(name="u_core", module="core"),),
                ),
                Scope(
                    name=f"{top}.u_core",
                    module="core",
                    ports=(Port(name=port_name, direction="out", width=width),),
                ),
            ),
        )

    async def test_swap_rebuilds_the_tree_and_keeps_the_selection(self) -> None:
        old = self._design("old_out")
        new = self._design("new_out", width=16)
        before = old.to_json()
        app = TrenApp(old, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_core"))
            self.assertIn("old_out", str(app.query_one("#ports").content))
            app._user_cut.add("top.u_core")
            app._cells_by_module["top"] = {}
            app._cell_pins_by_module["top"] = {}
            app._search_index
            self.assertIsNotNone(app._search_index_cache)

            app.set_design(new)
            await pilot.pause()

            self.assertIs(app.design, new)
            self.assertEqual(set(app._scopes), {"top", "top.u_core"})
            self.assertIsNotNone(app._current_node)
            self.assertEqual(app._current_node.data["scope"].name, "top.u_core")
            ports = str(app.query_one("#ports").content)
            self.assertIn("new_out", ports)
            self.assertNotIn("old_out", ports)
            self.assertTrue(
                any("new_out" in node.label.plain for node in app._visible())
            )
            self.assertIn("top.u_core", app._user_cut)
            self.assertEqual(app._cells_by_module, {})
            self.assertEqual(app._cell_pins_by_module, {})
            self.assertIsNone(app._search_index_cache)
            self.assertEqual(old.to_json(), before)

    async def test_swap_closes_the_trace_split(self) -> None:
        old = self._design("old_out")
        new = self._design("new_out")
        app = TrenApp(old, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._trace_open = True
            app._trace_root = TraceNode("top", "clk", None)
            app._trace_cursor = app._trace_root
            app._render_panes()
            await pilot.pause()
            self.assertTrue(app._trace_widget.display)

            app.set_design(new)
            await pilot.pause()

            self.assertFalse(app._trace_open)
            self.assertIsNone(app._trace_root)
            self.assertIsNone(app._trace_cursor)
            self.assertFalse(app._trace_widget.display)

    async def test_swap_keeps_the_cut_marker(self) -> None:
        old = self._design("old_out")
        new = self._design("new_out")
        app = TrenApp(old, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_core"))
            await pilot.press("X")
            await pilot.pause()
            self.assertEqual(app._current_node.label.plain, "u_core/✂")
            self.assertEqual(app._current_node.data["label"], "u_core/")

            app.set_design(new)
            await pilot.pause()

            self.assertEqual(app._current_node.label.plain, "u_core/✂")
            self.assertEqual(app._current_node.data["label"], "u_core/")
            self.assertIn("top.u_core", app._user_cut)
            self.assertIn("USER CUT", str(app.query_one("#ports").content))
            await pilot.press("X")
            await pilot.pause()
            self.assertEqual(app._current_node.label.plain, "u_core/")

    async def test_swap_updates_the_project_manifest(self) -> None:
        old = self._design("old_out")
        new = self._design("new_out")
        manifest = Manifest(sources=("a.sv",))
        app = TrenApp(old, settings=Config(), manifest=manifest)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            candidate = Manifest(sources=("a.sv", "b.sv"))
            app.set_design(new, manifest=candidate)
            await pilot.pause()

            self.assertIsNotNone(app.project)
            assert app.project is not None
            self.assertIs(app.project.design, new)
            self.assertIs(app.project.manifest, candidate)

    @staticmethod
    def _fixture_design(port_name: str) -> Design:
        """Module-keyed scopes, like the bundled fixture."""
        return Design(
            top="top",
            scopes=(
                Scope(
                    name="top",
                    module="top",
                    instances=(Instance(name="u_core", module="core"),),
                ),
                Scope(
                    name="core",
                    module="core",
                    ports=(Port(name=port_name, direction="out", width=8),),
                ),
            ),
        )

    async def test_swap_keeps_a_fixture_instance_under_its_parent(self) -> None:
        old = self._fixture_design("old_out")
        new = self._fixture_design("new_out")
        app = TrenApp(old, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_instance_row("top", "u_core"))

            app.set_design(new)
            await pilot.pause()

            self.assertIsNotNone(app._current_node)
            self.assertEqual(app._current_node.label.plain, "top/")

    async def test_mount_without_a_top_scope_stays_unselected(self) -> None:
        design = Design(
            top="missing",
            scopes=(Scope(name="root", module="root"),),
        )
        app = TrenApp(design, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            self.assertIsNone(app._current_node)
            self.assertEqual(app._index, -1)
            self.assertEqual(
                [node.label.plain for node in app._visible()], ["root/"]
            )

    async def test_swap_falls_back_to_the_new_top(self) -> None:
        old = self._design("old_out")
        new = self._design("new_out", top="other")
        app = TrenApp(old, settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_core"))

            app.set_design(new)
            await pilot.pause()

            self.assertIsNotNone(app._current_node)
            self.assertEqual(app._current_node.label.plain, "other/")
            self.assertEqual(app._scope_data(app._current_node).name, "other")


class TopModuleCandidatesTests(unittest.TestCase):
    """The switch-top list: roots in design order, then the rest A-Z."""

    def test_roots_come_first_then_the_other_modules_alphabetically(self) -> None:
        design = Design(
            top="top",
            scopes=(
                Scope(
                    name="top",
                    module="top",
                    instances=(Instance(name="u_core", module="core"),),
                ),
                Scope(name="zeta_root", module="zeta_root"),
                Scope(name="top.u_alu", module="alu"),
                Scope(name="top.u_core", module="core"),
                Scope(name="top.u_core.g[0]", module=None),
                Scope(
                    name="top.u_alu.u_sram",
                    module="sram_stub",
                    blackbox=True,
                ),
                Scope(
                    name="top.u_alu.u_missing",
                    module="missing",
                    unresolved=True,
                ),
            ),
        )

        self.assertEqual(
            _top_candidates(design),
            ["top", "zeta_root", "alu", "core", "sram_stub"],
        )

    def test_a_design_where_every_module_is_a_root_is_listed(self) -> None:
        design = Design(
            top="top",
            scopes=(
                Scope(name="top", module=None),
                Scope(name="core", module=None),
            ),
        )

        self.assertEqual(_top_candidates(design), ["top", "core"])


def _add_design(*, resolved: bool) -> Design:
    """A top with one ram instance that is either a stub or a real module."""
    return Design(
        top="top",
        scopes=(
            Scope(
                name="top",
                module="top",
                instances=(
                    Instance(
                        name="u_ram",
                        module="ram_model",
                        blackbox=not resolved,
                    ),
                ),
            ),
            Scope(
                name="top.u_ram",
                module="ram_model",
                blackbox=not resolved,
                unresolved=not resolved,
                ports=(
                    Port(
                        name="d",
                        direction="in" if resolved else "unknown",
                        width=8,
                    ),
                ),
            ),
        ),
    )


class AddSourcesTests(unittest.IsolatedAsyncioTestCase):
    """a: type paths into one batch, then one worker rebuild."""

    async def test_a_collects_paths_and_elaborates_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            (root / "b.v").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            manifest = Manifest(
                sources=("top.sv",), top="top", name="memory"
            )
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app = TrenApp(
                old, root=root, settings=Config(), manifest=manifest
            )
            app.elaborator = fake
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()

                modal = app.screen
                self.assertIsInstance(modal, AddSourcesScreen)
                assert isinstance(modal, AddSourcesScreen)
                self.assertIs(app.focused, modal.inputwidget)
                # page keys are not printable, so the Input does not consume
                # them; the modal must stop them before the tree pages behind.
                index = app._index
                await pilot.press("pagedown")
                await pilot.pause()
                self.assertEqual(app._index, index)

                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(modal.pending, [(root / "a.sv").resolve()])
                self.assertEqual(modal.inputwidget.value, "")
                self.assertIs(app.screen, modal)

                await pilot.press(*"b.v")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(
                    modal.pending,
                    [(root / "a.sv").resolve(), (root / "b.v").resolve()],
                )
                self.assertIn(
                    "2 file(s) pending", str(modal.pendinglabel.content)
                )

                await pilot.press("ctrl+enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.screen is not modal,
                )

                self.assertIsNone(app._add)
                self.assertEqual(len(calls), 1, "one rebuild for the batch")
                candidate = calls[0]
                self.assertEqual(
                    candidate.sources, ("top.sv", "a.sv", "b.v")
                )
                self.assertEqual(candidate.top, "top")
                self.assertEqual(candidate.name, "memory")
                self.assertIs(app.design, new)
                assert app.project is not None
                self.assertIs(app.project.manifest, candidate)
                self.assertIs(app.project.design, new)
                self.assertTrue(
                    any(
                        "resolved 1 unresolved scope(s)" in message
                        for message, _ in notes
                    ),
                    notes,
                )

    async def test_enter_on_an_empty_line_commits(self) -> None:
        """The terminal-safe commit path: Enter again after the last path."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(modal.inputwidget.value, "")
                self.assertEqual(len(modal.pending), 1)
                self.assertIs(app.screen, modal)

                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.screen is not modal,
                )

                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].sources, ("top.sv", "a.sv"))
                self.assertIs(app.design, new)

    async def test_ctrl_enter_adds_the_typed_path_before_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return _add_design(resolved=True)

            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                self.assertEqual(modal.inputwidget.value, "a.sv")

                await pilot.press("ctrl+enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.screen is not modal,
                )

                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].sources, ("top.sv", "a.sv"))
                self.assertEqual(modal.pending, [(root / "a.sv").resolve()])

    async def test_a_duplicate_at_commit_does_not_block_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return _add_design(resolved=True)

            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(
                    modal.pending, [(root / "a.sv").resolve()]
                )

                modal.inputwidget.value = "a.sv"
                await pilot.press("ctrl+enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.screen is not modal,
                )

                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].sources, ("top.sv", "a.sv"))

    async def test_ctrl_u_clears_the_input_and_keeps_the_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                selected = app._selected_scope_path()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"abc")
                await pilot.pause()
                self.assertEqual(modal.inputwidget.value, "abc")

                await pilot.press("ctrl+u")
                await pilot.pause()

                self.assertEqual(modal.inputwidget.value, "")
                self.assertEqual(app._selected_scope_path(), selected)

    async def test_the_commit_leaves_the_opened_design_file_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            manifest = Manifest(sources=("top.sv",), name="memory")
            design_path = root / "design.tren.toml"
            write_design_file(manifest, design_path, root)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=manifest,
                design_path=design_path,
            )
            app.elaborator = lambda candidate, warnings: _add_design(
                resolved=True
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.project is not None
                    and app.project.manifest.sources == ("top.sv", "a.sv"),
                )

                written = read_design_file(design_path, root=root)
                self.assertEqual(written.sources, ("top.sv",))
                self.assertTrue(app.design_modified)

    async def test_the_modal_rejects_a_bad_path_and_keeps_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "folder.sv").mkdir()
            (root / "notes.txt").write_text("")
            (root / "a.sv").write_text("")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.elaborator = lambda manifest, warnings: _add_design(
                resolved=True
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)

                for text, expected in (
                    ("missing.sv", "missing source file: missing.sv"),
                    ("folder.sv", "source that is not a file: folder.sv"),
                    ("notes.txt", "unsupported source file: notes.txt"),
                ):
                    with self.subTest(text=text):
                        modal.inputwidget.value = text
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertIn(
                            expected, str(modal.errorlabel.content)
                        )
                        self.assertEqual(modal.pending, [])
                        modal.inputwidget.value = ""

                modal.inputwidget.value = ""
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(
                    modal.pending, [(root / "a.sv").resolve()]
                )
                modal.inputwidget.value = "a.sv"
                await pilot.press("enter")
                await pilot.pause()
                self.assertIn(
                    "already in the batch", str(modal.errorlabel.content)
                )
                self.assertEqual(
                    modal.pending, [(root / "a.sv").resolve()]
                )

                await pilot.press("escape")
                await pilot.pause()
                self.assertIsNone(app._add)

    async def test_escape_discards_the_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            old = _add_design(resolved=False)
            manifest = Manifest(sources=("top.sv",))
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return _add_design(resolved=True)

            app = TrenApp(
                old, root=root, settings=Config(), manifest=manifest
            )
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.pause()

                await pilot.press("escape")
                await pilot.pause()

                self.assertIsNone(app._add)
                self.assertIsNot(app.screen, modal)
                self.assertEqual(calls, [])
                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, manifest)

    async def test_a_batch_with_no_resolution_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=False)
            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.elaborator = lambda manifest, warnings: new
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.press("ctrl+enter")
                await _wait_for(pilot, lambda: app.elaborating is None)

                self.assertIs(app.design, new)
                assert app.project is not None
                self.assertEqual(app.project.manifest.sources, ("top.sv", "a.sv"))
                self.assertIn(
                    "no unresolved scope resolved",
                    " ".join(message for message, _ in notes),
                )

    async def test_a_design_only_app_refuses(self) -> None:
        app = TrenApp(_add_design(resolved=False), settings=Config())
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("a")
            await pilot.pause()

            self.assertNotIsInstance(app.screen, AddSourcesScreen)
            self.assertIsNone(app._add)
            self.assertIn(
                "no manifest for this design",
                " ".join(message for message, _ in notes),
            )

    async def test_ctrl_f_appends_picked_files_to_the_pending_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            (root / "b.v").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.elaborator = fake
            picked: list[Path] = []

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                picked.append(path)
                return [(root / "a.sv").resolve(), (root / "b.v").resolve()]

            app.picker = picker

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("a")
                    await pilot.pause()
                    modal = app.screen
                    assert isinstance(modal, AddSourcesScreen)
                    await pilot.press(*"a.sv")
                    await pilot.press("enter")
                    await pilot.pause()

                    await pilot.press("ctrl+f")
                    await pilot.pause()

                    self.assertIs(app.screen, modal)
                    self.assertEqual(
                        modal.pending,
                        [(root / "a.sv").resolve(), (root / "b.v").resolve()],
                    )
                    self.assertIs(app.focused, modal.inputwidget)
                    self.assertIn(
                        "2 file(s) pending", str(modal.pendinglabel.content)
                    )

                    await pilot.press("ctrl+enter")
                    await _wait_for(
                        pilot,
                        lambda: app.elaborating is None
                        and app.screen is not modal,
                    )

            self.assertEqual(picked, [root])
            self.assertEqual(len(calls), 1, "one rebuild for the batch")
            self.assertEqual(calls[0].sources, ("top.sv", "a.sv", "b.v"))
            self.assertIs(app.design, new)

    async def test_ctrl_f_without_fzf_keeps_the_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            picked: list[Path] = []

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                picked.append(path)
                return None

            app.picker = picker
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch("tren.tui.fzf_path", return_value=None):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("a")
                    await pilot.pause()
                    await pilot.press("ctrl+f")
                    await pilot.pause()

                    modal = app.screen
                    assert isinstance(modal, AddSourcesScreen)
                    self.assertIs(app.focused, modal.inputwidget)

            self.assertEqual(picked, [])
            self.assertIn(
                "fzf not found", " ".join(message for message, _ in notes)
            )

    async def test_ctrl_f_reports_a_picker_failure_and_keeps_the_batch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                raise PickerError("fzf failed: boom")

            app.picker = picker
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("a")
                    await pilot.pause()
                    modal = app.screen
                    assert isinstance(modal, AddSourcesScreen)
                    await pilot.press(*"a.sv")
                    await pilot.press("enter")
                    await pilot.pause()

                    await pilot.press("ctrl+f")
                    await pilot.pause()

                    self.assertIs(app.screen, modal)
                    self.assertEqual(modal.pending, [(root / "a.sv").resolve()])

            self.assertTrue(
                any(
                    "fzf failed: boom" in message
                    and kwargs.get("severity") == "error"
                    for message, kwargs in notes
                ),
                notes,
            )

    async def test_ctrl_f_with_no_candidates_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.picker = lambda path, query=None: []
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("a")
                    await pilot.pause()
                    await pilot.press("ctrl+f")
                    await pilot.pause()

                    self.assertIsInstance(app.screen, AddSourcesScreen)

            self.assertIn(
                "no .sv or .v files under",
                " ".join(message for message, _ in notes),
            )


def _blackbox_design() -> Design:
    """A top with one ram instance whose module is marked `(* blackbox *)`."""
    return Design(
        top="top",
        scopes=(
            Scope(
                name="top",
                module="top",
                instances=(
                    Instance(
                        name="u_ram",
                        module="ram_model",
                        blackbox=True,
                    ),
                ),
            ),
            Scope(
                name="top.u_ram",
                module="ram_model",
                blackbox=True,
                blackbox_attr=True,
                ports=(Port(name="d", direction="in", width=8),),
            ),
        ),
    )


class ResolveScopeTests(unittest.IsolatedAsyncioTestCase):
    """f and F: add the files that declare the selected unresolved scope."""

    def _collect(self, app: TrenApp) -> list[tuple[str, dict]]:
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        return notes

    async def test_F_fills_the_picker_with_the_module_name(self) -> None:
        old = _add_design(resolved=False)
        app = TrenApp(
            old,
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        queries: list[str | None] = []
        app.picker = lambda path, query=None: queries.append(query)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.press("F")
                await pilot.pause()

        self.assertEqual(queries, ["ram_model"])

    async def test_the_f_box_ctrl_f_fills_the_picker_too(self) -> None:
        old = _add_design(resolved=False)
        app = TrenApp(
            old,
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        queries: list[str | None] = []
        app.picker = lambda path, query=None: queries.append(query)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.press("f")
                await pilot.pause()
                await pilot.press("ctrl+f")
                await pilot.pause()

        self.assertEqual(queries, ["ram_model"])

    async def test_the_setting_off_leaves_the_picker_query_empty(self) -> None:
        old = _add_design(resolved=False)
        app = TrenApp(
            old,
            root=Path("/project"),
            settings=Config(picker_module_query=False),
            manifest=Manifest(sources=("top.sv",)),
        )
        queries: list[str | None] = []
        app.picker = lambda path, query=None: queries.append(query)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.press("F")
                await pilot.pause()

        self.assertEqual(queries, [None])

    async def test_the_setting_off_also_empties_the_f_box_query(self) -> None:
        old = _add_design(resolved=False)
        app = TrenApp(
            old,
            root=Path("/project"),
            settings=Config(picker_module_query=False),
            manifest=Manifest(sources=("top.sv",)),
        )
        queries: list[str | None] = []
        app.picker = lambda path, query=None: queries.append(query)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.press("f")
                await pilot.pause()
                await pilot.press("ctrl+f")
                await pilot.pause()

        self.assertEqual(queries, [None])

    async def test_F_commits_a_file_that_resolves_the_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ram_model.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            manifest = Manifest(sources=("top.sv",), top="top", name="memory")
            calls: list[Manifest] = []
            picked: list[Path] = []

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                picked.append(path)
                return [(root / "ram_model.sv").resolve()]

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                warnings_out.append("candidate warning")
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=manifest,
            )
            app.picker = picker
            app.elaborator = fake
            notes = self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(
                        pilot,
                        lambda: app.elaborating is None and app.design is new,
                    )

                    self.assertEqual(picked, [root])
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(
                        calls[0].sources, ("top.sv", "ram_model.sv")
                    )
                    assert app.project is not None
                    self.assertIs(app.project.manifest, calls[0])
                    self.assertIs(app.project.design, new)
                    self.assertEqual(
                        app._selected_scope_path(), "top.u_ram"
                    )
                    self.assertIsNone(app._resolve)
                    self.assertEqual(app.last_warnings, ["candidate warning"])
                    self.assertEqual(
                        [
                            message
                            for message, kwargs in notes
                            if kwargs.get("title") == "elaboration warning"
                        ],
                        ["candidate warning"],
                    )
                    self.assertTrue(
                        any(
                            message == "resolved ram_model"
                            for message, _ in notes
                        ),
                        notes,
                    )

    async def test_f_types_a_path_that_resolves_the_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ram_model.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            manifest = Manifest(sources=("top.sv",), top="top", name="memory")
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=manifest,
            )
            app.elaborator = fake
            notes = self._collect(app)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("f")
                await pilot.pause()
                modal = app.screen
                self.assertIsInstance(modal, AddSourcesScreen)
                assert isinstance(modal, AddSourcesScreen)
                self.assertIs(app.focused, modal.inputwidget)
                self.assertEqual(
                    str(modal.query_one("#add-title").content),
                    "Add the sources that declare ram_model",
                )

                await pilot.press(*"ram_model.sv")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(
                    modal.pending, [(root / "ram_model.sv").resolve()]
                )

                await pilot.press("ctrl+enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None and app.design is new,
                )

                self.assertEqual(len(calls), 1, "one rebuild for the batch")
                self.assertEqual(
                    calls[0].sources, ("top.sv", "ram_model.sv")
                )
                self.assertIsNone(app._add)
                self.assertEqual(app._selected_scope_path(), "top.u_ram")
                self.assertTrue(
                    any(
                        message == "resolved ram_model"
                        for message, _ in notes
                    ),
                    notes,
                )

    async def test_a_file_that_does_not_resolve_asks_and_enter_keeps_it(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "other.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=False)
            manifest = Manifest(sources=("top.sv",), top="top", name="memory")
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                warnings_out.append("candidate warning")
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=manifest,
            )
            app.elaborator = fake
            app.last_warnings = ["live warning"]
            notes = self._collect(app)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("f")
                await pilot.pause()
                typed = app.screen
                self.assertIsInstance(typed, AddSourcesScreen)
                assert isinstance(typed, AddSourcesScreen)
                self.assertIn(
                    "ram_model", str(typed.query_one("#add-title").content)
                )
                await pilot.press(*"other.sv")
                await pilot.press("enter")
                await pilot.press("ctrl+enter")
                await _wait_for(pilot, lambda: app._resolve is not None)

                modal = app.screen
                self.assertIsInstance(modal, ResolveKeepScreen)
                self.assertIs(app._resolve, modal)
                assert isinstance(modal, ResolveKeepScreen)
                message = str(
                    modal.query_one("#resolve-message").content
                )
                self.assertIn(
                    "ram_model is still unresolved", message
                )
                self.assertEqual(
                    str(modal.query_one("#resolve-title").content),
                    "Keep the added source file?",
                )
                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, manifest)
                self.assertEqual(app.last_warnings, ["live warning"])
                self.assertFalse(
                    any(
                        kwargs.get("title") == "elaboration warning"
                        for _, kwargs in notes
                    ),
                    notes,
                )

                await pilot.press("enter")
                await _wait_for(pilot, lambda: app._resolve is None)

                self.assertEqual(len(calls), 1)
                self.assertIs(app.design, new)
                self.assertIs(app.project.manifest, calls[0])
                self.assertEqual(app.last_warnings, ["candidate warning"])
                self.assertEqual(
                    [
                        message
                        for message, kwargs in notes
                        if kwargs.get("title") == "elaboration warning"
                    ],
                    ["candidate warning"],
                )
                self.assertTrue(
                    any(
                        "kept" in message
                        and "ram_model is still unresolved" in message
                        for message, _ in notes
                    ),
                    notes,
                )

    async def test_the_keep_question_uses_the_plural_for_several_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            (root / "b.v").write_text("")
            old = _add_design(resolved=False)

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                return _add_design(resolved=False)

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(
                    sources=("top.sv",), top="top", name="memory"
                ),
            )
            app.picker = lambda path, query=None: [
                (root / "a.sv").resolve(),
                (root / "b.v").resolve(),
            ]
            app.elaborator = fake
            self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(pilot, lambda: app._resolve is not None)
                    modal = app.screen
                    assert isinstance(modal, ResolveKeepScreen)
                    self.assertEqual(
                        str(modal.query_one("#resolve-title").content),
                        "Keep the added source files?",
                    )
                    hint = str(modal.query_one("#resolve-hint").content)
                    self.assertIn("keep the files", hint)
                    self.assertIn("discard the files", hint)
                    self.assertIs(app.design, old)

                    await pilot.press("escape")
                    await _wait_for(pilot, lambda: app._resolve is None)

    async def test_escape_discards_the_file_and_restores_the_design(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "other.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=False)
            manifest = Manifest(sources=("top.sv",), top="top", name="memory")
            design_path = root / "memory.tren.toml"
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                warnings_out.append("candidate warning")
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=manifest,
                design_path=design_path,
            )
            app.picker = lambda path, query=None: [(root / "other.sv").resolve()]
            app.elaborator = fake
            app.last_warnings = ["live warning"]
            notes = self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(pilot, lambda: app._resolve is not None)
                    self.assertIs(app.design, old)
                    self.assertEqual(app.last_warnings, ["live warning"])
                    self.assertEqual(notes, [])

                    await pilot.press("escape")
                    await _wait_for(pilot, lambda: app._resolve is None)

                    self.assertIs(app.design, old)
                    assert app.project is not None
                    self.assertIs(app.project.manifest, manifest)
                    self.assertEqual(app.last_warnings, ["live warning"])
                    self.assertFalse(design_path.exists())
                    self.assertEqual(len(calls), 1)
                    self.assertFalse(
                        any(
                            kwargs.get("title") == "elaboration warning"
                            for _, kwargs in notes
                        ),
                        notes,
                    )
                    self.assertTrue(
                        any(
                            "discarded" in message
                            and "design unchanged" in message
                            for message, _ in notes
                        ),
                        notes,
                    )

    async def test_warnings_follow_the_keep_or_discard_decision(self) -> None:
        """Keep publishes the warning; discard leaves it and the live state."""

        async def run(
            decision: str,
        ) -> tuple[TrenApp, list[tuple[str, dict]], Design]:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                (root / "other.sv").write_text("")
                old = _add_design(resolved=False)
                new = _add_design(resolved=False)

                def fake(
                    candidate: Manifest, warnings_out: list[str]
                ) -> Design:
                    warnings_out.append("candidate warning")
                    return new

                app = TrenApp(
                    old,
                    root=root,
                    settings=Config(),
                    manifest=Manifest(
                        sources=("top.sv",), top="top", name="memory"
                    ),
                )
                app.picker = lambda path, query=None: [(root / "other.sv").resolve()]
                app.elaborator = fake
                app.last_warnings = ["live warning"]
                notes = self._collect(app)
                with mock.patch(
                    "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
                ):
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause()
                        self.assertTrue(app._select_path("top.u_ram"))
                        await pilot.pause()
                        await pilot.press("F")
                        await _wait_for(
                            pilot, lambda: app._resolve is not None
                        )
                        await pilot.press(decision)
                        await _wait_for(
                            pilot, lambda: app._resolve is None
                        )
            return app, notes, old

        app, notes, _ = await run("enter")
        self.assertEqual(app.last_warnings, ["candidate warning"])
        self.assertEqual(
            [
                message
                for message, kwargs in notes
                if kwargs.get("title") == "elaboration warning"
            ],
            ["candidate warning"],
        )

        app, notes, old = await run("escape")
        self.assertEqual(app.last_warnings, ["live warning"])
        self.assertFalse(
            any(
                kwargs.get("title") == "elaboration warning"
                for _, kwargs in notes
            ),
            notes,
        )
        self.assertIs(app.design, old)

    async def test_f_refuses_a_resolved_scope(self) -> None:
        app = TrenApp(
            _add_design(resolved=True),
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()

        self.assertEqual(picked, [])
        self.assertIn(
            "f resolves only an unresolved scope",
            " ".join(message for message, _ in notes),
        )

    async def test_f_refuses_a_user_cut(self) -> None:
        app = TrenApp(
            _add_design(resolved=False),
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        app._user_cut.add("top.u_ram")
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()

        self.assertEqual(picked, [])
        self.assertIn(
            "f does not resolve a user cut",
            " ".join(message for message, _ in notes),
        )

    async def test_f_refuses_a_declared_black_box(self) -> None:
        app = TrenApp(
            _blackbox_design(),
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()

        self.assertEqual(picked, [])
        self.assertIn(
            "f does not resolve a black box",
            " ".join(message for message, _ in notes),
        )

    async def test_F_keeps_the_same_scope_guards_as_f(self) -> None:
        async def refusal(design: Design, *, cut: bool) -> str:
            app = TrenApp(
                design,
                root=Path("/project"),
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            if cut:
                app._user_cut.add("top.u_ram")
            picked: list[Path] = []
            app.picker = lambda path, query=None: picked.append(path)
            notes = self._collect(app)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("F")
                await pilot.pause()

                self.assertEqual(picked, [])
                self.assertIsNone(app._add)

            return " ".join(message for message, _ in notes)

        resolved = await refusal(_add_design(resolved=True), cut=False)
        self.assertIn("F resolves only an unresolved scope", resolved)

        cut = await refusal(_add_design(resolved=False), cut=True)
        self.assertIn("F does not resolve a user cut", cut)

        blackbox = await refusal(_blackbox_design(), cut=False)
        self.assertIn("F does not resolve a black box", blackbox)

    async def test_f_needs_a_selection(self) -> None:
        design = Design(
            top="missing",
            scopes=(Scope(name="root", module="root"),),
        )
        app = TrenApp(
            design,
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertIsNone(app._current_node)
            await pilot.press("f")
            await pilot.pause()

        self.assertEqual(picked, [])
        self.assertIn(
            "f needs a selected unresolved scope",
            " ".join(message for message, _ in notes),
        )

    async def test_a_picker_abort_leaves_the_design_alone(self) -> None:
        old = _add_design(resolved=False)
        manifest = Manifest(sources=("top.sv",))
        calls: list[Manifest] = []

        def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
            calls.append(candidate)
            return _add_design(resolved=False)

        app = TrenApp(
            old, root=Path("/project"), settings=Config(), manifest=manifest
        )
        app.picker = lambda path, query=None: None
        app.elaborator = fake
        notes = self._collect(app)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("F")
                await pilot.pause()

                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, manifest)
                self.assertIsNone(app._resolve)

        self.assertEqual(calls, [])
        self.assertEqual(notes, [])

    async def test_a_picker_error_is_reported_and_keeps_the_design(self) -> None:
        old = _add_design(resolved=False)
        manifest = Manifest(sources=("top.sv",))
        app = TrenApp(
            old, root=Path("/project"), settings=Config(), manifest=manifest
        )

        def picker(
            path: Path, query: str | None = None
        ) -> list[Path] | None:
            raise PickerError("fzf failed: boom")

        app.picker = picker
        notes = self._collect(app)

        with mock.patch(
            "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
        ):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("F")
                await pilot.pause()

                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, manifest)

        self.assertTrue(
            any(
                "fzf failed: boom" in message
                and kwargs.get("severity") == "error"
                for message, kwargs in notes
            ),
            notes,
        )

    async def test_F_without_fzf_opens_the_typed_input(self) -> None:
        app = TrenApp(
            _add_design(resolved=False),
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        with mock.patch("tren.tui.fzf_path", return_value=None):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_ram"))
                await pilot.pause()
                await pilot.press("F")
                await pilot.pause()

                modal = app.screen
                self.assertIsInstance(modal, AddSourcesScreen)
                assert isinstance(modal, AddSourcesScreen)
                self.assertIs(app.focused, modal.inputwidget)
                self.assertIn(
                    "ram_model", str(modal.query_one("#add-title").content)
                )

        self.assertEqual(picked, [])
        message = " ".join(message for message, _ in notes)
        self.assertIn("fzf not found", message)
        self.assertIn("F opens the typed input", message)

    async def test_f_refuses_while_elaborating(self) -> None:
        app = TrenApp(
            _add_design(resolved=False),
            root=Path("/project"),
            settings=Config(),
            manifest=Manifest(sources=("top.sv",)),
        )
        app.elaborating = "other"
        picked: list[Path] = []
        app.picker = lambda path, query=None: picked.append(path)
        notes = self._collect(app)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()

        self.assertEqual(picked, [])
        self.assertIn(
            "elaborating other",
            " ".join(message for message, _ in notes),
        )

    async def test_f_refuses_while_the_keep_question_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "other.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=False)
            calls: list[Manifest] = []
            picked: list[Path] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                picked.append(path)
                return [(root / "other.sv").resolve()]

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.picker = picker
            app.elaborator = fake
            notes = self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(pilot, lambda: app._resolve is not None)

                    await pilot.press("F")
                    await pilot.pause()

                    self.assertEqual(len(picked), 1)
                    self.assertEqual(len(calls), 1)
                    self.assertIsNotNone(app._resolve)

                    await pilot.press("escape")
                    await _wait_for(pilot, lambda: app._resolve is None)

    async def test_ctrl_c_reaches_the_system_quit_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "other.sv").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=False)
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.picker = lambda path, query=None: [(root / "other.sv").resolve()]
            app.elaborator = fake
            hints: list[bool] = []
            app.action_help_quit = lambda: hints.append(True)
            self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(pilot, lambda: app._resolve is not None)
                    modal = app.screen

                    await pilot.press("ctrl+c")
                    await pilot.pause()

                    self.assertEqual(hints, [True])
                    self.assertIs(app.screen, modal)
                    self.assertIsNotNone(app._resolve)

                    await pilot.press("escape")
                    await _wait_for(pilot, lambda: app._resolve is None)

    async def test_a_backend_failure_keeps_the_live_design(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = _add_design(resolved=False)
            manifest = Manifest(sources=("top.sv",))
            (root / "other.sv").write_text("")
            error_log = root / "tren_error.log"

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                warnings_out.append("kept warning")
                raise subprocess.CalledProcessError(
                    1,
                    ["yosys", "-p", "read_verilog top.sv"],
                    stderr="parse error",
                )

            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=manifest,
                error_log=error_log,
            )
            app.picker = lambda path, query=None: [(root / "other.sv").resolve()]
            app.elaborator = fake
            app.last_warnings = ["live warning"]
            notes = self._collect(app)

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(app._select_path("top.u_ram"))
                    await pilot.pause()
                    await pilot.press("F")
                    await _wait_for(pilot, lambda: app.elaborating is None)

                    self.assertIs(app.design, old)
                    assert app.project is not None
                    self.assertIs(app.project.manifest, manifest)
                    self.assertEqual(app.last_warnings, ["live warning"])
                    self.assertIsNone(app._resolve)

            self.assertTrue(
                any(
                    "yosys failed (exit 1)" in message
                    and kwargs.get("severity") == "error"
                    for message, kwargs in notes
                ),
                notes,
            )


class DesignFileWriteTests(unittest.IsolatedAsyncioTestCase):
    """w: write the live design as a .tren.toml file that tren open reopens."""

    def _app(self, root: Path, **kwargs) -> TrenApp:
        manifest = Manifest(
            sources=("top.sv",), name="memory", top="top", incdirs=(".",)
        )
        (root / "top.sv").write_text("")
        return TrenApp(
            _add_design(resolved=False),
            root=root,
            settings=Config(),
            manifest=manifest,
            **kwargs,
        )

    async def test_w_writes_the_prefilled_name(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = self._app(root)
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()

                modal = app.screen
                self.assertIsInstance(modal, DesignFileScreen)
                assert isinstance(modal, DesignFileScreen)
                self.assertIs(app.focused, modal.inputwidget)
                self.assertEqual(modal.inputwidget.value, "memory.tren.toml")

                modal.inputwidget.value = "design"
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)

                written = (root / "design.tren.toml").resolve()
                self.assertTrue(written.exists())
                self.assertEqual(
                    read_design_file(written, root=root), app.project.manifest
                )
                assert app.project is not None
                self.assertEqual(app.project.design_path, written)
                self.assertIn(
                    f"wrote design file {written}",
                    " ".join(message for message, _ in notes),
                )

    async def test_w_overwrites_the_opened_design_file_and_keeps_the_root(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design = root / "design.tren.toml"
            design.write_text('root = "."\nsources = ["top.sv"]\n')
            app = self._app(root, design_path=design, design_root=root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()

                self.assertNotIsInstance(app.screen, DesignFileScreen)
                self.assertEqual(design_file_root(design), root)
                self.assertIn('root = "."', design.read_text())
                self.assertIn("incdirs", design.read_text())

    async def test_a_typed_name_without_a_suffix_gets_one(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = self._app(root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                modal.inputwidget.value = "alu_top"
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)

                self.assertTrue((root / "alu_top.tren.toml").is_file())

    async def test_a_foreign_suffix_keeps_the_modal_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("design.f", "design.toml", "design.json"):
                with self.subTest(name=name):
                    app = self._app(root)
                    async with app.run_test(size=(100, 30)) as pilot:
                        await pilot.pause()
                        await pilot.press("w")
                        await pilot.pause()
                        modal = app.screen
                        assert isinstance(modal, DesignFileScreen)
                        modal.inputwidget.value = name
                        await pilot.press("enter")
                        await pilot.pause()

                        self.assertIs(app.screen, modal)
                        self.assertIn(
                            DESIGN_SUFFIX, str(modal.noticelabel.content)
                        )
                        self.assertEqual(
                            [
                                path.name
                                for path in root.iterdir()
                                if path.name != "top.sv"
                            ],
                            [],
                        )

                        await pilot.press("escape")
                        await pilot.pause()

    async def test_the_bare_config_name_keeps_the_modal_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = self._app(root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                modal.inputwidget.value = DESIGN_SUFFIX
                await pilot.press("enter")
                await pilot.pause()

                self.assertIs(app.screen, modal)
                self.assertIn(
                    "project configuration file",
                    str(modal.noticelabel.content),
                )
                self.assertFalse((root / DESIGN_SUFFIX).exists())

                await pilot.press("escape")
                await pilot.pause()

    async def test_the_arrow_keys_do_not_move_the_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = self._app(root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                index = app._index

                await pilot.press("down")
                await pilot.pause()
                self.assertEqual(app._index, index)

                await pilot.press("up")
                await pilot.pause()
                self.assertEqual(app._index, index)

                await pilot.press("escape")
                await pilot.pause()

    async def test_W_prefills_the_opened_design_file_and_warns_overwrite(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            opened = root / "sources.tren.toml"
            opened.write_text('sources = ["top.sv"]\n')
            app = self._app(root, design_path=opened)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("W")
                await pilot.pause()

                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                self.assertEqual(modal.inputwidget.value, str(opened))

                await pilot.press("enter")
                await pilot.pause()
                self.assertIs(app.screen, modal)
                self.assertIn(
                    "press enter again", str(modal.noticelabel.content)
                )

                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)
                self.assertEqual(
                    read_design_file(opened, root=root), app.project.manifest
                )
                assert app.project is not None
                self.assertEqual(app.project.design_path, opened.resolve())

    async def test_W_saves_the_design_to_a_different_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            opened = root / "sources.tren.toml"
            opened.write_text('sources = ["top.sv"]\n')
            app = self._app(root, design_path=opened)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("W")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                modal.inputwidget.value = "other"
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)

                other = (root / "other.tren.toml").resolve()
                assert app.project is not None
                self.assertEqual(
                    read_design_file(other, root=root), app.project.manifest
                )
                self.assertEqual(app.project.design_path, other)
                self.assertEqual(
                    opened.read_text(), 'sources = ["top.sv"]\n'
                )

    async def test_an_existing_file_asks_before_the_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "design.tren.toml"
            target.write_text("# keep me\n")
            app = self._app(root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                modal.inputwidget.value = "design.tren.toml"

                await pilot.press("enter")
                await pilot.pause()
                self.assertIs(app.screen, modal)
                self.assertEqual(target.read_text(), "# keep me\n")
                self.assertIn(
                    "press enter again", str(modal.noticelabel.content)
                )

                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)
                self.assertIn("TREN design file", target.read_text())
                self.assertNotEqual(target.read_text(), "# keep me\n")

    async def test_an_edited_path_needs_a_new_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first = root / "first.tren.toml"
            second = root / "second.tren.toml"
            first.write_text("# first\n")
            second.write_text("# second\n")
            app = self._app(root)

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, DesignFileScreen)
                modal.inputwidget.value = "first.tren.toml"
                await pilot.press("enter")
                await pilot.pause()
                self.assertIs(app.screen, modal)

                modal.inputwidget.value = "second.tren.toml"
                await pilot.press("enter")
                await pilot.pause()
                self.assertIs(app.screen, modal)
                self.assertEqual(second.read_text(), "# second\n")

    async def test_a_design_only_app_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(_add_design(resolved=False), root=root, settings=Config())
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()

                self.assertNotIsInstance(app.screen, DesignFileScreen)
                self.assertIsNone(app._design_file)
                self.assertIn(
                    "no manifest for this design",
                    " ".join(message for message, _ in notes),
                )

            self.assertEqual(list(root.iterdir()), [])

    async def test_a_rebuild_in_flight_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = self._app(root)
            app.elaborating = "memory"
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()

                self.assertNotIsInstance(app.screen, DesignFileScreen)
                self.assertIn(
                    "elaborating memory",
                    " ".join(message for message, _ in notes),
                )

    async def test_an_add_sources_commit_marks_the_project_modified(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            manifest = Manifest(sources=("top.sv",), name="memory")
            design_path = root / "design.tren.toml"
            write_design_file(manifest, design_path, root)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=manifest,
                design_path=design_path,
            )
            app.elaborator = lambda candidate, warnings: _add_design(
                resolved=True
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("a")
                await pilot.pause()
                modal = app.screen
                assert isinstance(modal, AddSourcesScreen)
                await pilot.press(*"a.sv")
                await pilot.press("enter")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.project is not None
                    and app.project.manifest.sources == ("top.sv", "a.sv"),
                )

                written = read_design_file(design_path, root=root)
                self.assertEqual(written.sources, ("top.sv",))
                self.assertTrue(app.design_modified)
                self.assertIn(
                    PROJECT_MODIFIED_MARK,
                    str(app.query_one("#status").content),
                )

                await pilot.press("w")
                await pilot.pause()
                self.assertNotIsInstance(app.screen, DesignFileScreen)

                written = read_design_file(design_path, root=root)
                self.assertEqual(written.sources, ("top.sv", "a.sv"))
                self.assertFalse(app.design_modified)
                self.assertNotIn(
                    PROJECT_MODIFIED_MARK,
                    str(app.query_one("#status").content),
                )


class DesignModifiedTests(unittest.TestCase):
    """The live manifest is compared with the opened design file baseline."""

    def test_matching_the_baseline_clears_the_modified_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design_path = root / "design.tren.toml"
            opened = Manifest(sources=("top.sv",), name="memory")
            write_design_file(opened, design_path, root)
            app = TrenApp(
                _add_design(resolved=True),
                root=root,
                settings=Config(),
                manifest=opened,
                design_path=design_path,
            )
            changed = Manifest(sources=("top.sv", "a.sv"), name="memory")
            assert app.project is not None

            app.project = replace(app.project, manifest=changed)
            self.assertTrue(app.design_modified)

            app.project = replace(app.project, manifest=opened)
            self.assertFalse(app.design_modified)


class DesignFileEditTests(unittest.IsolatedAsyncioTestCase):
    """ctrl+e: edit the session design file, then reload or keep the design."""

    def _session(
        self,
        root: Path,
        *,
        top: str = "top",
        design: Design | None = None,
    ) -> tuple[TrenApp, Manifest, Path, Design]:
        (root / "top.sv").write_text("")
        manifest = Manifest(sources=("top.sv",), name="memory", top=top)
        design_path = write_design_file(
            manifest, root / "design.tren.toml", root
        )
        live = _add_design(resolved=False) if design is None else design
        app = TrenApp(
            live,
            root=root,
            settings=Config(editor_command="fake-editor"),
            manifest=manifest,
            design_path=design_path,
            error_log=root / "tren_error.log",
        )
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        app.notes = notes  # type: ignore[attr-defined]
        return app, manifest, design_path, live

    def _manifest_session(
        self,
        root: Path,
        *,
        top: str = "top",
        design: Design | None = None,
    ) -> tuple[TrenApp, Manifest, Design]:
        (root / "top.sv").write_text("")
        manifest = Manifest(sources=("top.sv",), name="memory", top=top)
        live = _add_design(resolved=False) if design is None else design
        app = TrenApp(
            live,
            root=root,
            settings=Config(editor_command="fake-editor"),
            manifest=manifest,
            error_log=root / "tren_error.log",
        )
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        app.notes = notes  # type: ignore[attr-defined]
        return app, manifest, live

    def _status(self, app: TrenApp) -> str:
        return str(app.query_one("#status").content)

    async def test_ctrl_e_edits_the_bare_path_and_reloads_the_design(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, design_path, old = self._session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )
            updated = _add_design(resolved=True)
            argv_seen: list[list[str]] = []
            candidates: list[Manifest] = []

            def editor(argv: list[str]) -> None:
                argv_seen.append(argv)
                write_design_file(changed, design_path, root)

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                candidates.append(candidate)
                return updated

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )

                self.assertEqual(argv_seen, [["fake-editor", str(design_path)]])

                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is updated,
                )
                status = self._status(app)

            self.assertIs(app.design, updated)
            assert app.project is not None
            self.assertEqual(
                app.project.manifest.sources, ("top.sv", "a.sv")
            )
            self.assertEqual(candidates[0].sources, ("top.sv", "a.sv"))
            self.assertNotIn("design file changed (ctrl+e)", status)
            self.assertNotIn(PROJECT_MODIFIED_MARK, status)
            self.assertEqual(
                app.design_digest, DesignDigest.read(design_path)
            )
            self.assertTrue(
                any(
                    "reloaded design from" in message
                    for message, _ in app.notes
                ),
                app.notes,
            )
            self.assertIsNot(app.design, old)

    async def test_keep_keeps_the_design_and_the_marker_survives_moves(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, manifest, design_path, old = self._session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(changed, design_path, root)

            app.editor_runner = editor
            marker = "design file changed (ctrl+e)"

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("escape")
                await pilot.pause()

                self.assertIs(app.design, old)
                self.assertIn(marker, self._status(app))

                await pilot.press("j")
                await pilot.pause()
                self.assertIn(marker, self._status(app))

                await pilot.press("2")
                await pilot.pause()
                self.assertIn(marker, self._status(app))

                await pilot.press("w")
                await pilot.pause()
                self.assertNotIsInstance(app.screen, DesignFileScreen)
                status = self._status(app)

            self.assertNotIn(marker, status)
            self.assertEqual(
                read_design_file(design_path, root=root).sources,
                manifest.sources,
            )
            self.assertEqual(
                app.design_digest, DesignDigest.read(design_path)
            )

    async def test_a_bad_design_file_keeps_the_live_design_and_marker(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, design_path, old = self._session(root)

            def editor(argv: list[str]) -> None:
                design_path.write_text("sources = [\n")

            app.editor_runner = editor

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: any(
                        "reload failed" in message
                        for message, _ in app.notes
                    ),
                )
                status = self._status(app)

            self.assertIs(app.design, old)
            self.assertIn("design file changed (ctrl+e)", status)

    async def test_a_backend_failure_keeps_the_live_design_and_marker(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, design_path, old = self._session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(changed, design_path, root)

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                raise subprocess.CalledProcessError(1, ["yosys"])

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.elaborating is None)
                status = self._status(app)

            self.assertIs(app.design, old)
            self.assertIn("design file changed (ctrl+e)", status)
            self.assertTrue(
                any(
                    kwargs.get("title") == "elaboration failed"
                    for _, kwargs in app.notes
                ),
                app.notes,
            )

    async def test_ctrl_e_creates_a_temp_draft_and_cleans_it_when_unchanged(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            calls: list[list[str]] = []

            def editor(argv: list[str]) -> None:
                calls.append(argv)
                path = Path(argv[1])
                self.assertTrue(path.is_file())
                self.assertEqual(path.name, "draft.tren.toml")
                text = path.read_text()
                self.assertIn("TREN design file", text)
                self.assertIn('"top.sv"', text)
                self.assertNotIn('"../', text)

            app.editor_runner = editor

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot,
                    lambda: any(
                        message == "design file unchanged"
                        for message, _ in app.notes
                    ),
                )
                draft = Path(calls[0][1])

                self.assertEqual(calls, [["fake-editor", str(draft)]])
                self.assertFalse(draft.exists())
                self.assertIsNone(app._draft_path)
                self.assertIsNone(app._draft_digest)
                self.assertIsNone(app.design_digest)
                assert app.project is not None
                self.assertIsNone(app.project.design_path)
                self.assertIs(app.design, old)
                self.assertEqual(
                    [path.name for path in root.iterdir()], ["top.sv"]
                )

    async def test_a_changed_temp_draft_reloads_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )
            updated = _add_design(resolved=True)
            drafts: list[Path] = []
            candidates: list[Manifest] = []

            def editor(argv: list[str]) -> None:
                path = Path(argv[1])
                drafts.append(path)
                write_design_file(changed, path, root, base=root)

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                candidates.append(candidate)
                return updated

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                self.assertTrue(drafts[0].is_file())

                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is updated,
                )
                status = self._status(app)

                self.assertFalse(drafts[0].exists())
                self.assertIsNone(app._draft_path)
                self.assertIsNone(app._draft_digest)
                self.assertIsNone(app.design_digest)
                assert app.project is not None
                self.assertIsNone(app.project.design_path)

            self.assertIsNot(app.design, old)
            self.assertEqual(candidates[0].sources, ("top.sv", "a.sv"))
            self.assertNotIn("design file changed (ctrl+e)", status)
            self.assertTrue(
                any(
                    "reloaded design from temporary file" in message
                    for message, _ in app.notes
                ),
                app.notes,
            )

    async def test_a_relative_source_in_the_draft_resolves_from_the_session_root(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            (root / "a.sv").write_text("")
            updated = _add_design(resolved=True)
            candidates: list[Manifest] = []

            def editor(argv: list[str]) -> None:
                Path(argv[1]).write_text(
                    'sources = ["top.sv", "a.sv"]\n'
                )

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                candidates.append(candidate)
                return updated

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is updated,
                )

            self.assertEqual(candidates[0].sources, ("top.sv", "a.sv"))
            self.assertIs(app.design, updated)
            self.assertIsNot(app.design, old)

    async def test_keep_keeps_a_temp_draft_for_the_next_ctrl_e(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )
            marker = "design file changed (ctrl+e)"

            def editor(argv: list[str]) -> None:
                write_design_file(
                    changed, Path(argv[1]), root, base=root
                )

            app.editor_runner = editor

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("escape")
                await pilot.pause()

                draft = app._draft_path
                baseline = app._draft_digest
                self.assertIsNotNone(draft)
                assert draft is not None
                self.assertTrue(draft.is_file())
                self.assertIn(marker, self._status(app))
                self.assertIs(app.design, old)

                calls: list[list[str]] = []
                app.editor_runner = calls.append
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                self.assertEqual(calls, [["fake-editor", str(draft)]])
                self.assertEqual(app._draft_digest, baseline)

                await pilot.press("escape")
                await pilot.pause()
                self.assertIn(marker, self._status(app))
                self.assertEqual(app._draft_path, draft)
                self.assertTrue(draft.is_file())

    async def test_ctrl_e_recreates_a_deleted_temp_draft(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, _ = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(
                    changed, Path(argv[1]), root, base=root
                )

            app.editor_runner = editor

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("escape")
                await pilot.pause()
                old_draft = app._draft_path
                assert old_draft is not None
                self.assertTrue(old_draft.is_file())
                old_draft.unlink()

                calls: list[list[str]] = []

                def record(argv: list[str]) -> None:
                    calls.append(argv)
                    self.assertTrue(Path(argv[1]).is_file())

                app.editor_runner = record
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot,
                    lambda: any(
                        message == "design file unchanged"
                        for message, _ in app.notes
                    ),
                )
                new_draft = Path(calls[0][1])

                self.assertNotEqual(new_draft, old_draft)
                self.assertFalse(old_draft.exists())
                self.assertFalse(new_draft.exists())
                self.assertIsNone(app._draft_path)

    async def test_w_clears_a_kept_temp_draft_and_uses_the_real_name(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, manifest, _ = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(
                    changed, Path(argv[1]), root, base=root
                )

            app.editor_runner = editor
            marker = "design file changed (ctrl+e)"

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("escape")
                await pilot.pause()
                draft = app._draft_path
                assert draft is not None
                self.assertTrue(draft.is_file())
                self.assertIn(marker, self._status(app))

                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                self.assertIsInstance(modal, DesignFileScreen)
                assert isinstance(modal, DesignFileScreen)
                self.assertEqual(
                    modal.inputwidget.value, f"{manifest.name}.tren.toml"
                )
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.screen is not modal)
                status = self._status(app)

                self.assertFalse(draft.exists())
                self.assertIsNone(app._draft_path)
                self.assertIsNone(app._draft_digest)
                assert app.project is not None
                saved = (root / f"{manifest.name}.tren.toml").resolve()
                self.assertEqual(app.project.design_path, saved)
                self.assertEqual(
                    app.design_digest, DesignDigest.read(saved)
                )

            self.assertNotIn(marker, status)

    async def test_a_kept_temp_draft_is_removed_when_the_session_ends(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, _ = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(
                    changed, Path(argv[1]), root, base=root
                )

            app.editor_runner = editor
            draft: Path | None = None

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("escape")
                await pilot.pause()
                draft = app._draft_path
                assert draft is not None
                self.assertTrue(draft.is_file())

            assert draft is not None
            self.assertFalse(draft.exists())
            self.assertIsNone(app._draft_path)
            self.assertIsNone(app._draft_digest)
            self.assertIsNone(app._draft_dir)

    async def test_a_design_only_session_has_no_manifest_message(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(editor_command="fake-editor"),
            )
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await pilot.pause()

            self.assertEqual(calls, [])
            self.assertIsNone(app.project)
            self.assertIsNone(app._draft_dir)
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(
                [message for message, _ in notes],
                ["no manifest for this design; cannot create a design file"],
            )

    async def test_a_temp_write_failure_opens_no_editor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(sources=("a\ud800b.sv",), name="memory")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(editor_command="fake-editor"),
                manifest=manifest,
            )
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot,
                    lambda: any(
                        message.startswith(
                            "cannot write the temporary design file"
                        )
                        for message, _ in notes
                    ),
                )

            self.assertEqual(calls, [])
            self.assertIsNone(app._draft_dir)
            self.assertIsNone(app._draft_path)
            self.assertIsNone(app._draft_digest)
            assert app.project is not None
            self.assertIsNone(app.project.design_path)
            self.assertFalse(
                any(
                    kwargs.get("severity") != "error"
                    for _, kwargs in notes
                )
            )

    async def test_a_temp_create_failure_opens_no_editor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, _ = self._manifest_session(root)
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            with mock.patch(
                "tren.tui.tempfile.TemporaryDirectory",
                side_effect=OSError("no temp space"),
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("ctrl+e")
                    await _wait_for(
                        pilot,
                        lambda: any(
                            message.startswith(
                                "cannot create a temporary design file"
                            )
                            for message, _ in notes
                        ),
                    )

            self.assertEqual(calls, [])
            self.assertIsNone(app._draft_dir)
            self.assertIsNone(app._draft_path)
            self.assertIsNone(app._draft_digest)
            assert app.project is not None
            self.assertIsNone(app.project.design_path)
            self.assertFalse(
                any(
                    kwargs.get("severity") != "error"
                    for _, kwargs in notes
                )
            )

    async def test_a_temp_backend_failure_keeps_the_draft_and_marker(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )

            def editor(argv: list[str]) -> None:
                write_design_file(
                    changed, Path(argv[1]), root, base=root
                )

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                raise subprocess.CalledProcessError(1, ["yosys"])

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.elaborating is None)

                draft = app._draft_path
                assert draft is not None
                self.assertTrue(draft.is_file())
                self.assertIn(
                    "design file changed (ctrl+e)", self._status(app)
                )
                assert app.project is not None
                self.assertIsNone(app.project.design_path)
                self.assertIs(app.design, old)

    async def test_an_unchanged_file_reports_and_keeps_the_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, design_path, old = self._session(root)
            digest = DesignDigest.read(design_path)
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot,
                    lambda: any(
                        message == "design file unchanged"
                        for message, _ in app.notes
                    ),
                )
                self.assertNotIsInstance(app.screen, DesignReloadScreen)
                status = self._status(app)

            self.assertEqual(len(calls), 1)
            self.assertIs(app.design, old)
            self.assertEqual(app.design_digest, digest)
            self.assertNotIn("design file changed (ctrl+e)", status)

    async def test_a_file_with_no_top_keeps_the_live_top_and_warns(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live = Design(
                top="alu",
                scopes=(
                    Scope(
                        name="alu",
                        module="alu",
                        ports=(
                            Port(name="y", direction="out", width=8),
                        ),
                    ),
                ),
            )
            app, _, design_path, _ = self._session(
                root, top="alu", design=live
            )
            reloaded = Design(
                top="alu",
                scopes=(
                    Scope(
                        name="alu",
                        module="alu",
                        ports=(
                            Port(name="z", direction="out", width=8),
                        ),
                    ),
                ),
            )
            candidates: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                candidates.append(candidate)
                return reloaded

            app.elaborator = fake
            design_path.write_text('sources = ["top.sv"]\n')

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                app._design_file_edited(
                    design_path, app.design_digest, ephemeral=False
                )
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertEqual(candidates[0].top, "alu")
            self.assertIs(app.design, reloaded)
            self.assertTrue(
                any(
                    "design file names no top; using alu" in message
                    for message, _ in app.notes
                ),
                app.notes,
            )

    async def test_a_reload_uses_the_top_the_file_names(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, design_path, _ = self._session(root)
            reloaded = Design(
                top="alu",
                scopes=(
                    Scope(
                        name="alu",
                        module="alu",
                        ports=(
                            Port(name="y", direction="out", width=8),
                        ),
                    ),
                ),
            )
            candidates: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                candidates.append(candidate)
                return reloaded

            app.elaborator = fake
            design_path.write_text(
                'top = "alu"\nsources = ["top.sv"]\n'
            )

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                app._design_file_edited(
                    design_path, app.design_digest, ephemeral=False
                )
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertEqual(candidates[0].top, "alu")
            self.assertEqual(app.design.top, "alu")

    async def test_ctrl_e_is_refused_while_elaborating(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                app.elaborating = "memory"
                await pilot.press("ctrl+e")
                await pilot.pause()
                app.elaborating = None

            self.assertEqual(calls, [])
            self.assertIsNone(app._draft_dir)
            self.assertIsNone(app._draft_path)
            self.assertIs(app.design, old)
            self.assertTrue(
                any(
                    "wait for it to finish" in message
                    for message, _ in app.notes
                ),
                app.notes,
            )

    async def test_a_malformed_editor_command_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "top.sv").write_text("")
            manifest = Manifest(sources=("top.sv",), name="memory", top="top")
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(editor_command='"unterminated'),
                manifest=manifest,
                error_log=root / "tren_error.log",
            )
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertFalse(app._run_editor(["top.sv"]))
                await pilot.pause()

            self.assertEqual(calls, [])

    async def test_a_second_edit_before_enter_is_not_applied(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, old = self._manifest_session(root)
            first = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )
            second = Manifest(
                sources=("top.sv", "b.sv"), name="memory", top="top"
            )
            marker = "design file changed (ctrl+e)"

            def editor(argv: list[str]) -> None:
                write_design_file(first, Path(argv[1]), root, base=root)

            app.editor_runner = editor

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                draft = app._draft_path
                assert draft is not None
                self.assertTrue(draft.is_file())
                write_design_file(second, draft, root, base=root)
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: any(
                        message
                        == "design file changed again; press ctrl+e"
                        for message, _ in app.notes
                    ),
                )
                status = self._status(app)

                self.assertIs(app.design, old)
                self.assertIn(marker, status)
                self.assertEqual(app._draft_path, draft)
                self.assertTrue(draft.is_file())
                self.assertIsNone(app.elaborating)
                assert app.project is not None
                self.assertIsNone(app.project.design_path)

            self.assertIs(app.design, old)

    async def test_ctrl_e_leaves_end_of_line_to_a_focused_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, _, _ = self._manifest_session(root)
            calls: list[list[str]] = []
            app.editor_runner = calls.append

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("w")
                await pilot.pause()
                modal = app.screen
                self.assertIsInstance(modal, DesignFileScreen)
                assert isinstance(modal, DesignFileScreen)
                self.assertIs(app.focused, modal.inputwidget)

                await pilot.press("a", "b", "c")
                await pilot.press("home")
                self.assertEqual(modal.inputwidget.cursor_position, 0)

                await pilot.press("ctrl+e")
                await pilot.pause()

                self.assertEqual(modal.inputwidget.value, "abc")
                self.assertEqual(modal.inputwidget.cursor_position, 3)
                self.assertIs(app.screen, modal)
                self.assertEqual(calls, [])
                self.assertIsNone(app._draft_path)

    async def test_a_reload_leaves_the_edited_design_file_unchanged(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app, manifest, design_path, old = self._session(root)
            marker = "# keep this comment\n"
            changed = Manifest(
                sources=("top.sv", "a.sv"), name="memory", top="top"
            )
            updated = _add_design(resolved=True)
            edited: list[str] = []

            def editor(argv: list[str]) -> None:
                write_design_file(changed, design_path, root)
                text = marker + design_path.read_text()
                design_path.write_text(text)
                edited.append(text)

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                return updated

            app.editor_runner = editor
            app.elaborator = fake

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+e")
                await _wait_for(
                    pilot, lambda: isinstance(app.screen, DesignReloadScreen)
                )
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is updated,
                )

            assert edited
            self.assertEqual(design_path.read_text(), edited[0])
            self.assertIn(marker, design_path.read_text())
            self.assertIs(app.design, updated)
            self.assertIsNot(app.design, old)


class DefaultPickerTests(unittest.TestCase):
    def test_the_default_picker_uses_the_git_mode_setting(self) -> None:
        app = TrenApp(
            Design(top="top"), settings=Config(picker_git_mode=True)
        )
        with mock.patch(
            "tren.tui.pick_sources", return_value=[]
        ) as pick:
            self.assertEqual(app._default_picker(Path("/rtl")), [])
        self.assertTrue(pick.call_args.kwargs["git_mode"])


class PickSourcesTests(unittest.IsolatedAsyncioTestCase):
    """A: pick one batch with fzf (injected), then one worker rebuild."""

    async def test_A_picks_a_batch_and_elaborates_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            (root / "b.v").write_text("")
            old = _add_design(resolved=False)
            new = _add_design(resolved=True)
            manifest = Manifest(
                sources=("top.sv",), top="top", name="memory"
            )
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return new

            app = TrenApp(
                old, root=root, settings=Config(), manifest=manifest
            )
            app.elaborator = fake
            picked: list[Path] = []

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                picked.append(path)
                return [(root / "a.sv").resolve(), (root / "b.v").resolve()]

            app.picker = picker
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("A")
                    await _wait_for(
                        pilot,
                        lambda: app.elaborating is None and app.design is new,
                    )

            self.assertEqual(picked, [root])
            self.assertEqual(len(calls), 1, "one rebuild for the batch")
            candidate = calls[0]
            self.assertEqual(
                candidate.sources, ("top.sv", "a.sv", "b.v")
            )
            self.assertEqual(candidate.top, "top")
            self.assertEqual(candidate.name, "memory")
            self.assertIs(app.design, new)
            assert app.project is not None
            self.assertIs(app.project.manifest, candidate)
            self.assertTrue(
                any(
                    "resolved 1 unresolved scope(s)" in message
                    for message, _ in notes
                ),
                notes,
            )

    async def test_escape_keeps_the_design_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = _add_design(resolved=False)
            manifest = Manifest(sources=("top.sv",), top="top")
            calls: list[Manifest] = []

            def fake(candidate: Manifest, warnings_out: list[str]) -> Design:
                calls.append(candidate)
                return _add_design(resolved=True)

            app = TrenApp(
                old, root=root, settings=Config(), manifest=manifest
            )
            app.elaborator = fake
            app.picker = lambda path, query=None: None

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("A")
                    await pilot.pause()
                    self.assertNotIsInstance(app.screen, AddSourcesScreen)

            self.assertEqual(calls, [])
            self.assertIs(app.design, old)
            assert app.project is not None
            self.assertIs(app.project.manifest, manifest)

    async def test_missing_fzf_falls_back_to_the_typed_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = TrenApp(
                _add_design(resolved=False),
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch("tren.tui.fzf_path", return_value=None):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("A")
                    await pilot.pause()

                    self.assertIsInstance(app.screen, AddSourcesScreen)
                    self.assertIsNotNone(app._add)
                    self.assertIn(
                        "fzf not found",
                        " ".join(message for message, _ in notes),
                    )

    async def test_no_source_files_under_root_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = _add_design(resolved=False)
            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )
            app.picker = lambda path, query=None: []
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("A")
                    await pilot.pause()

            self.assertIs(app.design, old)
            self.assertIn(
                "no .sv or .v files under",
                " ".join(message for message, _ in notes),
            )

    async def test_a_picker_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = _add_design(resolved=False)
            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=Manifest(sources=("top.sv",)),
            )

            def picker(
                path: Path, query: str | None = None
            ) -> list[Path] | None:
                raise PickerError("fzf failed: boom")

            app.picker = picker
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    await pilot.press("A")
                    await pilot.pause()

            self.assertIs(app.design, old)
            self.assertTrue(
                any(
                    "fzf failed: boom" in message
                    and kwargs.get("severity") == "error"
                    for message, kwargs in notes
                ),
                notes,
            )


class SearchInputKeyTests(unittest.IsolatedAsyncioTestCase):
    """ctrl+u edits the finder query, not the tree behind the modal."""

    async def test_ctrl_u_clears_the_query_and_keeps_the_tree(self) -> None:
        app = TrenApp(_add_design(resolved=False), settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            selected = app._selected_scope_path()
            await pilot.press("slash")
            await pilot.pause()
            search = app.screen
            assert isinstance(search, SearchScreen)
            await pilot.press(*"abc")
            await pilot.pause()
            self.assertEqual(search.inputwidget.value, "abc")

            await pilot.press("ctrl+u")
            await pilot.pause()

            self.assertEqual(search.inputwidget.value, "")
            self.assertEqual(app._selected_scope_path(), selected)


def _worker_design(port_name: str) -> Design:
    """Two tree rows (top and its u_core instance) with one output port."""
    return Design(
        top="top",
        scopes=(
            Scope(
                name="top",
                module="top",
                instances=(Instance(name="u_core", module="core"),),
            ),
            Scope(
                name="top.u_core",
                module="core",
                ports=(Port(name=port_name, direction="out", width=8),),
            ),
        ),
    )


class RecentUpdateTests(unittest.IsolatedAsyncioTestCase):
    """The session keeps one recent row, and it shows the live state."""

    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="tren-recent-tui-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.store = RecentStore(self.root / "state" / "recent.json")

    def _app(self, request: LaunchRequest) -> TrenApp:
        (self.root / "top.sv").write_text("")
        manifest = Manifest(sources=("top.sv",), top="top", name="memory")
        return TrenApp(
            _add_design(resolved=False),
            root=self.root,
            settings=Config(),
            manifest=manifest,
            request=request,
            recent_store=self.store,
        )

    async def test_a_request_names_the_recorded_row(self) -> None:
        source = (self.root / "top.sv").resolve()
        request = LaunchRequest(target=source, top="top", root=self.root)
        self.store.add(request.to_entry())
        app = self._app(request)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertIs(app.session_request, request)
            self.assertEqual(app.recent_key, request.to_entry().key)
            self.assertEqual(len(self.store.load()), 1)

    async def test_added_sources_update_the_same_row(self) -> None:
        source = (self.root / "top.sv").resolve()
        extra = (self.root / "extra.sv").resolve()
        request = LaunchRequest(target=source, top="top", root=self.root)
        self.store.add(request.to_entry())
        app = self._app(request)
        extra.write_text("")
        new = _add_design(resolved=True)
        app.elaborator = lambda candidate, warnings_out: new

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("a")
            await pilot.pause()
            await pilot.press(*"extra.sv")
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("ctrl+enter")
            await _wait_for(
                pilot,
                lambda: app.elaborating is None and app.project.manifest.sources
                == ("top.sv", "extra.sv"),
            )

        entries = self.store.load()
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0].target)
        self.assertEqual(entries[0].files, (str(source), str(extra)))
        self.assertEqual(entries[0].top, "top")
        self.assertEqual(app.recent_key, entries[0].key)

    async def test_writing_a_design_file_updates_the_row(self) -> None:
        source = (self.root / "top.sv").resolve()
        request = LaunchRequest(target=source, top="top", root=self.root)
        self.store.add(request.to_entry())
        app = self._app(request)
        design = self.root / "design.tren.toml"

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._design_saved(design)
            await pilot.pause()

        entries = self.store.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].target, design.resolve())
        self.assertEqual(entries[0].files, ())
        self.assertIsNone(entries[0].top)
        self.assertEqual(app.recent_key, entries[0].key)


async def _wait_for(pilot, predicate, timeout: float = 5.0) -> None:
    """Pause the app until `predicate` is true; fail after `timeout`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition did not become true in time")
        await pilot.pause(0.01)


def _palette_rows(app: TrenApp) -> list[str]:
    """The palette's visible rows as plain text (name, padding, key)."""
    option_list = app.screen.query_one(OptionList)
    return [
        str(option_list.get_option_at_index(index).prompt)
        for index in range(option_list.option_count)
    ]


class CommandMapTests(unittest.TestCase):
    """Every palette row runs an app action that also has that key."""

    def test_each_key_is_the_key_of_the_same_action(self) -> None:
        keys_by_action: dict[str, set[str]] = {}
        for binding in TrenApp.BINDINGS:
            keys_by_action.setdefault(binding.action, set()).add(binding.key)
        for doc in COMMANDS:
            self.assertIn(
                doc.key,
                keys_by_action.get(doc.action, set()),
                f"{doc.name}: {doc.key} does not reach {doc.action}",
            )
            self.assertTrue(
                hasattr(TrenApp, f"action_{doc.action}"),
                f"{doc.name}: no action_{doc.action}",
            )

    def test_every_other_binding_is_a_command(self) -> None:
        actions = {binding.action for binding in TrenApp.BINDINGS}
        self.assertEqual(
            actions - COMMAND_EXCLUDED_ACTIONS,
            {doc.action for doc in COMMANDS},
            "a new binding needs a palette row or a COMMAND_EXCLUDED_ACTIONS entry",
        )

    def test_the_row_shows_the_name_then_the_key(self) -> None:
        for doc in COMMANDS:
            plain = command_prompt(doc).plain
            self.assertTrue(plain.startswith(doc.name), plain)
            self.assertEqual(plain.split()[-1], doc.key, plain)


class CommandPaletteTests(unittest.IsolatedAsyncioTestCase):
    """ctrl+p opens textual's palette with the TREN actions in it."""

    async def test_ctrl_p_lists_a_tren_command_with_its_key(self) -> None:
        app = TrenApp(load_design(), settings=Config())
        async with app.run_test(size=(110, 32)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertTrue(CommandPalette.is_open(app))
            await _wait_for(
                pilot,
                lambda: any("Zoom the active pane" in row for row in _palette_rows(app)),
            )
            zoom = [row for row in _palette_rows(app) if "Zoom the active pane" in row]
            self.assertEqual(zoom[0].split()[-1], "z", zoom)

    async def test_a_filtered_row_runs_the_action_and_closes(self) -> None:
        app = TrenApp(load_design(), settings=Config())
        async with app.run_test(size=(110, 32)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+p")
            await pilot.pause()
            await pilot.press(*"zoom")
            await _wait_for(pilot, lambda: len(_palette_rows(app)) == 1)
            self.assertIn("Zoom the active pane", _palette_rows(app)[0])
            await pilot.press("down")
            await pilot.pause()
            await pilot.press("enter")
            await _wait_for(pilot, lambda: app.zoomed)
            self.assertFalse(CommandPalette.is_open(app), "enter closes the palette")

    async def test_escape_closes_without_running_a_command(self) -> None:
        app = TrenApp(load_design(), settings=Config())
        async with app.run_test(size=(110, 32)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertTrue(CommandPalette.is_open(app))
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(CommandPalette.is_open(app))
            self.assertFalse(app.zoomed)

    async def test_ctrl_u_does_not_move_the_tree_under_the_palette(self) -> None:
        app = TrenApp(_add_design(resolved=False), settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app._select_path("top.u_ram"))
            await pilot.pause()
            selected = app._selected_scope_path()
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertTrue(CommandPalette.is_open(app))
            await pilot.press("ctrl+u")
            await pilot.pause()
            self.assertTrue(CommandPalette.is_open(app))
            self.assertEqual(app._selected_scope_path(), selected)

    async def test_ctrl_p_is_refused_while_the_finder_is_open(self) -> None:
        app = TrenApp(_add_design(resolved=False), settings=Config())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("slash")
            await pilot.pause()
            self.assertIsInstance(app.screen, SearchScreen)
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertFalse(CommandPalette.is_open(app))
            self.assertIsInstance(app.screen, SearchScreen)


class DefaultElaboratorTests(unittest.TestCase):
    """The default rebuild anchors the backends and the cache like `tren open`."""

    def test_it_uses_the_project_root_and_cache(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",), name="live")
        app = TrenApp(
            design,
            root=Path("/project"),
            settings=Config(),
            manifest=manifest,
            cache=Path("/project/.cache"),
        )
        warnings: list[str] = []

        def fake(candidate, root, *, cache, warnings_out):
            warnings_out.append("warning")
            return design

        with mock.patch("tren.tui.elaborate", side_effect=fake) as run:
            result = app._elaborate_default(manifest, warnings)

        self.assertIs(result, design)
        self.assertEqual(warnings, ["warning"])
        args, kwargs = run.call_args
        self.assertEqual(args, (manifest, Path("/project")))
        self.assertEqual(kwargs["cache"].directory, Path("/project/.cache"))
        self.assertEqual(kwargs["cache"].root, Path("/project"))
        self.assertEqual(kwargs["warnings_out"], warnings)

    def test_a_design_only_app_uses_its_root_and_the_config(self) -> None:
        design = Design(top="top")
        app = TrenApp(
            design,
            root=Path("/project"),
            settings=Config(cache_dir="config-cache"),
        )
        with mock.patch("tren.tui.elaborate", return_value=design) as run:
            app._elaborate_default(Manifest(sources=("a.sv",)), [])

        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["cache"].directory, Path("config-cache"))
        self.assertEqual(kwargs["cache"].root, Path("/project"))


@unittest.skipUnless(
    shutil.which("yosys") and shutil.which("slang-hier") and shutil.which("slang"),
    "requires the nix dev shell (yosys/slang on PATH)",
)
class DefaultElaboratorAcceptanceTests(unittest.TestCase):
    """The default rebuild resolves a black box with the real backends."""

    def test_the_added_file_gives_the_scope_real_directions(self) -> None:
        repo = Path(__file__).resolve().parents[1]
        source = repo / "docs" / "examples" / "unresolved-module" / "memory_top.sv"
        ram_model = """\
module ram_model
  (input logic clk,
   input logic [7:0] address,
   input logic [31:0] write_data,
   output logic [31:0] read_data);
  assign read_data = write_data;
endmodule
"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copy(source, root / "memory_top.sv")
            (root / "ram_model.sv").write_text(ram_model)
            manifest = import_sources(
                [str(root / "memory_top.sv")], root=root, top="memory_top"
            )
            initial = elaborate(manifest, root)
            before = initial.scope("memory_top.u_memory")
            assert before is not None
            self.assertTrue(before.unresolved)
            self.assertEqual(
                {port.direction for port in before.ports}, {"unknown"}
            )

            app = TrenApp(
                initial,
                root=root,
                settings=Config(),
                manifest=manifest,
                cache=root / "cache",
            )
            candidate = add_sources(
                manifest, [str(root / "ram_model.sv")], root=root
            )
            warnings: list[str] = []
            design = app._elaborate_default(candidate, warnings)

            after = design.scope("memory_top.u_memory")
            assert after is not None
            self.assertFalse(after.unresolved)
            self.assertEqual(
                {port.name: port.direction for port in after.ports},
                {
                    "clk": "in",
                    "address": "in",
                    "write_data": "in",
                    "read_data": "out",
                },
            )
            self.assertTrue(
                len(design.boundaries) > len(initial.boundaries)
            )
            self.assertEqual(warnings, [])


@unittest.skipUnless(
    shutil.which("yosys") and shutil.which("slang-hier") and shutil.which("slang"),
    "requires the nix dev shell (yosys/slang on PATH)",
)
class ResolveActionAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    """The f and F actions resolve an unresolved scope with the real backends."""

    RAM_MODEL = """\
module ram_model
  (input logic clk,
   input logic [7:0] address,
   input logic [31:0] write_data,
   output logic [31:0] read_data);
  assign read_data = write_data;
endmodule
"""

    async def _resolve_flow(self, key: str) -> None:
        repo = Path(__file__).resolve().parents[1]
        source = repo / "docs" / "examples" / "unresolved-module" / "memory_top.sv"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copy(source, root / "memory_top.sv")
            (root / "ram_model.sv").write_text(self.RAM_MODEL)
            manifest = import_sources(
                [str(root / "memory_top.sv")], root=root, top="memory_top"
            )
            initial = elaborate(manifest, root)
            before = initial.scope("memory_top.u_memory")
            assert before is not None
            self.assertTrue(before.unresolved)
            app = TrenApp(
                initial,
                root=root,
                settings=Config(),
                manifest=manifest,
                cache=root / "cache",
            )
            app.picker = lambda path, query=None: [(root / "ram_model.sv").resolve()]
            notes: list[tuple[str, dict]] = []
            app.notify = lambda message, **kwargs: notes.append(
                (message, kwargs)
            )

            with mock.patch(
                "tren.tui.fzf_path", return_value=Path("/usr/bin/fzf")
            ):
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause()
                    self.assertTrue(
                        app._select_path("memory_top.u_memory")
                    )
                    await pilot.pause()
                    await pilot.press(key)
                    await pilot.pause()
                    if key == "f":
                        modal = app.screen
                        self.assertIsInstance(modal, AddSourcesScreen)
                        await pilot.press(*"ram_model.sv")
                        await pilot.press("enter")
                        await pilot.press("ctrl+enter")
                    await _wait_for(
                        pilot,
                        lambda: app.elaborating is None
                        and app.design is not initial,
                    )

                    after = app.design.scope("memory_top.u_memory")
                    assert after is not None
                    self.assertFalse(after.unresolved)
                    self.assertEqual(
                        {
                            port.name: port.direction
                            for port in after.ports
                        },
                        {
                            "clk": "in",
                            "address": "in",
                            "write_data": "in",
                            "read_data": "out",
                        },
                    )
                    self.assertGreater(
                        len(app.design.boundaries),
                        len(initial.boundaries),
                    )
                    self.assertEqual(
                        app._selected_scope_path(), "memory_top.u_memory"
                    )
                    self.assertIsNone(app._resolve)
                    assert app.project is not None
                    self.assertIn(
                        "ram_model.sv", app.project.manifest.sources
                    )
                    self.assertTrue(
                        any(
                            message == "resolved ram_model"
                            for message, _ in notes
                        ),
                        notes,
                    )

    async def test_f_types_a_path_that_resolves_the_stub_scope(self) -> None:
        await self._resolve_flow("f")

    async def test_F_picks_a_file_that_resolves_the_stub_scope(self) -> None:
        await self._resolve_flow("F")


class TopSwitchTests(unittest.IsolatedAsyncioTestCase):
    """t: pick another declared module and rebuild the whole design."""

    async def test_t_on_the_fixture_drive_refuses_and_keeps_the_app(self) -> None:
        app = TrenApp(load_design(), settings=Config())
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("t")
            await pilot.pause()

            self.assertIsNone(app._top_switch)
            self.assertEqual(len(app.screen_stack), 1)
            self.assertEqual(app.title, "tren: top")

        self.assertIn(
            "no manifest for this design; cannot switch the top",
            " ".join(message for message, _ in notes),
        )

    async def test_arrow_keys_move_the_picker_and_switch_the_chosen_module(
        self,
    ) -> None:
        old = Design(
            top="top",
            scopes=(
                Scope(name="top", module="top"),
                Scope(name="shared", module="shared"),
                Scope(name="top.u_core", module="core"),
            ),
        )
        new = Design(
            top="core",
            scopes=(
                Scope(
                    name="core",
                    module="core",
                    ports=(Port(name="out", direction="out", width=8),),
                ),
            ),
        )
        current = Manifest(sources=("a.sv",), top="top", name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        app.notify = lambda message, **kwargs: None
        calls: list[str] = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            calls.append(manifest.top)
            return new

        app.elaborator = fake

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("t")
            await _wait_for(pilot, lambda: app._top_switch is not None)
            modal = app._top_switch
            assert isinstance(modal, TopModuleScreen)
            self.assertEqual(modal.rows, ["top (current)", "shared", "core"])

            await pilot.press("down")
            self.assertEqual(modal.index, 1)
            self.assertEqual(modal.listwidget.index, 1)
            await pilot.press("down")
            self.assertEqual(modal.index, 2)
            self.assertEqual(modal.listwidget.index, 2)
            await pilot.press("enter")
            await _wait_for(
                pilot, lambda: app.elaborating is None and app.design is new
            )

            self.assertEqual(calls, ["core"])
            self.assertEqual(app.design.top, "core")
            self.assertEqual(app._selected_scope_path(), "core")
            self.assertEqual(app.title, "tren: core")

    async def test_a_switch_top_leaves_the_design_file_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = Design(
                top="top",
                scopes=(
                    Scope(name="top", module="top"),
                    Scope(name="top.u_core", module="core"),
                ),
            )
            new = Design(
                top="core",
                scopes=(Scope(name="core", module="core"),),
            )
            current = Manifest(sources=("a.sv",), top="top", name="live")
            design_path = write_design_file(
                current, root / "live.tren.toml", root
            )
            app = TrenApp(
                old,
                root=root,
                settings=Config(),
                manifest=current,
                design_path=design_path,
            )
            app.notify = lambda message, **kwargs: None
            app.elaborator = lambda manifest, warnings: new

            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("t")
                await _wait_for(pilot, lambda: app._top_switch is not None)
                await pilot.press("j")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None and app.design is new,
                )

                self.assertEqual(app.design.top, "core")
                self.assertEqual(
                    read_design_file(design_path, root=root).top, "top"
                )
                self.assertTrue(app.design_modified)
                self.assertIn(
                    PROJECT_MODIFIED_MARK,
                    str(app.query_one("#status").content),
                )

    async def test_a_failed_switch_keeps_the_old_design_and_cuts(self) -> None:
        old = _worker_design("old_out")
        current = Manifest(sources=("a.sv",), top="top", name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            raise subprocess.CalledProcessError(
                1,
                ["yosys", "-p", "hierarchy -top core"],
                stderr="no such module",
            )

        app.elaborator = fake
        with tempfile.TemporaryDirectory() as td:
            app.error_log = Path(td) / "tren_error.log"
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app._select_path("top.u_core"))
                app._user_cut.add("top.u_core")
                await pilot.press("t")
                await _wait_for(pilot, lambda: app._top_switch is not None)
                modal = app._top_switch
                assert isinstance(modal, TopModuleScreen)
                modal_rows = modal.rows
                await pilot.press("j")
                await pilot.press("enter")
                await _wait_for(pilot, lambda: app.last_error is not None)

                self.assertEqual(modal_rows, ["top (current)", "core"])
                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, current)
                self.assertEqual(app.project.manifest.top, "top")
                self.assertEqual(app._selected_scope_path(), "top.u_core")
                self.assertEqual(app._user_cut, {"top.u_core"})
                self.assertEqual(app.title, "tren: top")

        self.assertTrue(
            any(
                kwargs.get("severity") == "error"
                and "yosys failed (exit 1)" in message
                for message, kwargs in notes
            ),
            notes,
        )

    async def test_a_switch_drops_a_cut_with_no_scope_in_the_new_design(
        self,
    ) -> None:
        old = Design(
            top="top",
            scopes=(
                Scope(name="top", module="top"),
                Scope(name="top.u_core", module="core"),
                Scope(name="shared", module="shared"),
                Scope(name="shared.u_core", module="core"),
            ),
        )
        new = Design(
            top="shared",
            scopes=(
                Scope(name="shared", module="shared"),
                Scope(name="shared.u_core", module="core"),
            ),
        )
        current = Manifest(sources=("a.sv",), top="top", name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        notes: list[tuple[str, dict]] = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        calls: list[Manifest] = []
        entered = threading.Event()
        release = threading.Event()

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            calls.append(manifest)
            entered.set()
            if not release.wait(10):
                raise AssertionError("the test did not release the rebuild")
            return new

        app.elaborator = fake
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._user_cut.add("shared")
            await pilot.press("t")
            await _wait_for(pilot, lambda: app._top_switch is not None)
            modal = app._top_switch
            assert isinstance(modal, TopModuleScreen)
            self.assertEqual(modal.rows, ["top (current)", "shared", "core"])
            await pilot.press("j")
            await pilot.press("enter")
            await _wait_for(pilot, entered.is_set)
            app._user_cut.add("top.u_core")
            release.set()
            await _wait_for(
                pilot, lambda: app.elaborating is None and app.design is new
            )

            self.assertEqual([manifest.top for manifest in calls], ["shared"])
            self.assertIs(app.design, new)
            self.assertEqual(app._user_cut, {"shared"})
            self.assertEqual(app.title, "tren: shared")

        self.assertTrue(
            any(
                "dropped cut" in message and "top.u_core" in message
                for message, _ in notes
            ),
            notes,
        )
        self.assertTrue(
            any(message == "top is now shared" for message, _ in notes),
            notes,
        )

    async def test_the_picker_materialises_a_bounded_window(self) -> None:
        total = TopModuleScreen.MAX_ROWS + 50
        names = [f"mod{i:03d}" for i in range(total)]
        old = Design(
            top=names[0],
            scopes=tuple(Scope(name=name, module=name) for name in names),
        )
        current = Manifest(sources=("a.sv",), top=names[0], name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        app.notify = lambda message, **kwargs: None
        calls: list[str] = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            calls.append(manifest.top)
            return Design(
                top=manifest.top,
                scopes=(Scope(name=manifest.top, module=manifest.top),),
            )

        app.elaborator = fake
        target = names[TopModuleScreen.MAX_ROWS + 10]

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("t")
            await _wait_for(pilot, lambda: app._top_switch is not None)
            modal = app._top_switch
            assert isinstance(modal, TopModuleScreen)
            self.assertEqual(len(modal.rows), total)
            self.assertEqual(
                len(modal.listwidget.children), TopModuleScreen.MAX_ROWS
            )
            self.assertEqual(modal.countlabel.content, f"{total} modules")
            self.assertEqual(modal.index, 0)
            self.assertEqual(modal.listwidget.index, 0)

            modal._move(TopModuleScreen.MAX_ROWS + 10)
            await pilot.pause()

            self.assertEqual(modal.index, TopModuleScreen.MAX_ROWS + 10)
            self.assertGreater(modal._wstart, 0)
            self.assertEqual(
                modal.listwidget.index, modal.index - modal._wstart
            )
            await pilot.press("enter")
            await _wait_for(
                pilot,
                lambda: app.elaborating is None and app.design.top == target,
            )

        self.assertEqual(calls, [target])
        self.assertEqual(app.design.top, target)
        self.assertEqual(app.title, f"tren: {target}")

    async def test_a_click_moves_only_and_enter_switches(self) -> None:
        old = Design(
            top="top",
            scopes=(
                Scope(name="top", module="top"),
                Scope(name="shared", module="shared"),
                Scope(name="core", module="core"),
            ),
        )
        new = Design(
            top="core",
            scopes=(Scope(name="core", module="core"),),
        )
        current = Manifest(sources=("a.sv",), top="top", name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        app.notify = lambda message, **kwargs: None
        calls: list[str] = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            calls.append(manifest.top)
            return new

        app.elaborator = fake

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("t")
            await _wait_for(pilot, lambda: app._top_switch is not None)
            modal = app._top_switch
            assert isinstance(modal, TopModuleScreen)
            item = modal.listwidget.children[2]
            modal.on_list_view_selected(
                ListView.Selected(modal.listwidget, item, 2)
            )
            await pilot.pause()

            self.assertEqual(modal.index, 2)
            self.assertEqual(modal.listwidget.index, 2)
            self.assertEqual(calls, [])
            self.assertIs(app.design, old)

            await pilot.press("enter")
            await _wait_for(
                pilot, lambda: app.elaborating is None and app.design is new
            )

        self.assertEqual(calls, ["core"])
        self.assertEqual(app.design.top, "core")

    async def test_the_initial_cursor_starts_on_the_current_top(self) -> None:
        old = Design(
            top="zeta_root",
            scopes=(
                Scope(name="alpha_root", module="alpha_root"),
                Scope(name="zeta_root", module="zeta_root"),
            ),
        )
        current = Manifest(sources=("a.sv",), top="zeta_root", name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        app.notify = lambda message, **kwargs: None

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("t")
            await _wait_for(pilot, lambda: app._top_switch is not None)
            modal = app._top_switch
            assert isinstance(modal, TopModuleScreen)
            self.assertEqual(
                modal.rows, ["alpha_root", "zeta_root (current)"]
            )
            self.assertEqual(modal.index, 1)
            self.assertEqual(modal.listwidget.index, 1)

            await pilot.press("escape")
            await pilot.pause()
            self.assertIsNone(app._top_switch)


@unittest.skipUnless(
    shutil.which("yosys") and shutil.which("slang-hier") and shutil.which("slang"),
    "requires the nix dev shell (yosys/slang on PATH)",
)
class TopSwitchAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    """t switches the demo design to a non-root module with the real tools."""

    async def test_t_switches_to_core_and_elaborates_real_directions(
        self,
    ) -> None:
        repo = Path(__file__).resolve().parents[1]
        manifest = load_manifest(
            repo / "tests" / "rtl" / "demo.tren.toml", root=repo
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = IrCache(root / "cache", root=repo)
            initial = elaborate(manifest, repo, cache=cache)
            app = TrenApp(
                initial,
                root=repo,
                settings=Config(),
                manifest=manifest,
                cache=root / "cache",
            )
            app.notify = lambda message, **kwargs: None

            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                self.assertEqual(app.title, "tren: top")
                await pilot.press("t")
                await _wait_for(pilot, lambda: app._top_switch is not None)
                modal = app._top_switch
                assert isinstance(modal, TopModuleScreen)
                self.assertEqual(
                    modal.rows,
                    [
                        "top (current)",
                        "alu",
                        "core",
                        "sram_stub",
                    ],
                )
                self.assertEqual(modal.modules, ["top", "alu", "core", "sram_stub"])
                self.assertEqual(modal.index, 0)

                await pilot.press("j")
                await pilot.press("j")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None and app.design is not initial,
                )

                self.assertEqual(app.design.top, "core")
                self.assertEqual(app._selected_scope_path(), "core")
                self.assertEqual(app.title, "tren: core")
                top = app.design.scope("core")
                assert top is not None
                self.assertEqual(
                    {port.name: port.direction for port in top.ports},
                    {"a": "in", "b": "in", "alu_result": "out"},
                )

                retained = app.design.scope("top")
                assert retained is not None
                self.assertIsNotNone(_parse_src(retained.src))
                self.assertEqual(
                    {port.name: port.direction for port in retained.ports},
                    {"hi": "in", "lo": "in", "out": "out"},
                )

                core_design = app.design
                await pilot.press("t")
                await _wait_for(pilot, lambda: app._top_switch is not None)
                again = app._top_switch
                assert isinstance(again, TopModuleScreen)
                self.assertEqual(
                    again.rows,
                    ["core (current)", "top", "alu", "sram_stub"],
                )
                await pilot.press("j")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is not core_design,
                )

                self.assertEqual(app.design.top, "top")
                self.assertEqual(app._selected_scope_path(), "top")
                self.assertEqual(app.title, "tren: top")

    async def test_t_switches_a_read_slang_design_to_a_non_root_module(
        self,
    ) -> None:
        repo = Path(__file__).resolve().parents[1]
        manifest = load_manifest(
            repo / "tests" / "sv" / "sv_constructs.tren.toml", root=repo
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = IrCache(root / "cache", root=repo)
            initial = elaborate(manifest, repo, cache=cache)
            self.assertIn("read_slang", initial.created_by or "")
            app = TrenApp(
                initial,
                root=repo,
                settings=Config(),
                manifest=manifest,
                cache=root / "cache",
            )
            app.notify = lambda message, **kwargs: None

            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                await pilot.press("t")
                await _wait_for(pilot, lambda: app._top_switch is not None)
                modal = app._top_switch
                assert isinstance(modal, TopModuleScreen)
                self.assertEqual(
                    modal.rows,
                    ["sv_constructs (current)", "sv_leaf"],
                )
                await pilot.press("j")
                await pilot.press("enter")
                await _wait_for(
                    pilot,
                    lambda: app.elaborating is None
                    and app.design is not initial,
                )

                self.assertEqual(app.design.top, "sv_leaf")
                self.assertEqual(app._selected_scope_path(), "sv_leaf")
                leaf = app.design.scope("sv_leaf")
                assert leaf is not None
                self.assertTrue(leaf.nets)
                self.assertIsNotNone(app.design.scope("sv_constructs"))


class ElaborationWorkerTests(unittest.IsolatedAsyncioTestCase):
    """A live rebuild runs off the UI thread and commits only on success."""

    async def test_a_candidate_is_elaborated_off_the_ui_thread(self) -> None:
        old = _worker_design("old_out")
        new = _worker_design("new_out")
        current = Manifest(sources=("a.sv",), name="live")
        candidate = Manifest(sources=("a.sv", "b.sv"), name="live")
        app = TrenApp(old, settings=Config(), manifest=current)
        notes = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        threads = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            threads.append(threading.get_ident())
            warnings_out.append("no declaration for 1 module(s)")
            return new

        app.elaborator = fake
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app.elaborate_candidate(candidate))
            await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertIs(app.design, new)
            self.assertEqual(len(threads), 1)
            self.assertNotEqual(threads[0], threading.get_ident())
            assert app.project is not None
            self.assertIs(app.project.manifest, candidate)
            self.assertEqual(
                app.last_warnings, ["no declaration for 1 module(s)"]
            )
            self.assertTrue(
                any(
                    message == "no declaration for 1 module(s)"
                    and kwargs.get("severity") == "warning"
                    for message, kwargs in notes
                )
            )

    async def test_a_slow_rebuild_keeps_the_ui_responsive(self) -> None:
        old = _worker_design("old_out")
        new = _worker_design("new_out")
        current = Manifest(sources=("a.sv",), name="live")
        candidate = Manifest(sources=("a.sv", "b.sv"), name="live")
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            calls.append(manifest)
            entered.set()
            if not release.wait(10):
                raise AssertionError("the test did not release the rebuild")
            return new

        app = TrenApp(old, settings=Config(), manifest=current)
        app.elaborator = fake
        app.notify = lambda *args, **kwargs: None
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            start = app._index
            self.assertTrue(app.elaborate_candidate(candidate))
            await _wait_for(pilot, entered.is_set)

            self.assertIn(
                "elaborating live...", str(app.query_one("#status").content)
            )
            await asyncio.wait_for(pilot.press("j"), timeout=2.0)
            await pilot.pause()
            self.assertNotEqual(app._index, start)

            self.assertFalse(app.elaborate_candidate(candidate))
            self.assertEqual(len(calls), 1)

            release.set()
            await _wait_for(pilot, lambda: app.elaborating is None)
            self.assertIs(app.design, new)
            assert app.project is not None
            self.assertIs(app.project.manifest, candidate)
            self.assertNotIn(
                "elaborating", str(app.query_one("#status").content)
            )

    async def test_on_success_can_discard_the_candidate(self) -> None:
        old = _worker_design("old_out")
        new = _worker_design("new_out")
        candidate = Manifest(sources=("a.sv", "b.sv"), name="live")
        app = TrenApp(old, settings=Config(), manifest=Manifest(sources=("a.sv",)))
        notes = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))
        seen = []

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            warnings_out.append("candidate warning")
            return new

        def discard(
            manifest: Manifest, design: Design, warnings: list[str]
        ) -> bool:
            seen.append((manifest, design, warnings))
            return False

        app.elaborator = fake
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(
                app.elaborate_candidate(candidate, on_success=discard)
            )
            await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertEqual(
                seen, [(candidate, new, ["candidate warning"])]
            )
            self.assertIs(app.design, old)
            self.assertEqual(app.last_warnings, [])
            self.assertEqual(notes, [])

    async def test_on_success_commit_publishes_the_warnings(self) -> None:
        old = _worker_design("old_out")
        new = _worker_design("new_out")
        candidate = Manifest(sources=("a.sv", "b.sv"), name="live")
        app = TrenApp(old, settings=Config(), manifest=Manifest(sources=("a.sv",)))
        notes = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            warnings_out.append("candidate warning")
            return new

        def keep(
            manifest: Manifest, design: Design, warnings: list[str]
        ) -> bool:
            app.set_design(design, manifest=manifest)
            return True

        app.elaborator = fake
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(
                app.elaborate_candidate(candidate, on_success=keep)
            )
            await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertIs(app.design, new)
            assert app.project is not None
            self.assertIs(app.project.manifest, candidate)
            self.assertEqual(app.last_warnings, ["candidate warning"])
            self.assertEqual(len(notes), 1)
            message, kwargs = notes[0]
            self.assertEqual(message, "candidate warning")
            self.assertEqual(kwargs.get("severity"), "warning")

    async def test_a_backend_failure_keeps_the_live_design(self) -> None:
        old = _worker_design("old_out")
        current = Manifest(sources=("a.sv",), name="live")
        candidate = Manifest(sources=("a.sv", "b.sv"), name="live")
        with tempfile.TemporaryDirectory() as td:
            error_log = Path(td) / "tren_error.log"
            app = TrenApp(
                old,
                root=Path(td),
                settings=Config(),
                manifest=current,
                error_log=error_log,
            )
            app.last_warnings = ["live warning"]
            notes = []
            app.notify = lambda message, **kwargs: notes.append((message, kwargs))

            def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
                warnings_out.append("kept warning")
                raise subprocess.CalledProcessError(
                    1,
                    ["yosys", "-p", "read_verilog a.sv"],
                    stderr="parse error",
                )

            app.elaborator = fake
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                self.assertTrue(app.elaborate_candidate(candidate))
                await _wait_for(pilot, lambda: app.elaborating is None)

                self.assertIs(app.design, old)
                assert app.project is not None
                self.assertIs(app.project.manifest, current)
                self.assertIsNone(app.elaborating)
                self.assertEqual(app.last_warnings, ["live warning"])
                self.assertIn(
                    "yosys failed (exit 1)", app.last_error or ""
                )
                self.assertEqual(len(notes), 1)
                message, kwargs = notes[0]
                self.assertIn("yosys failed (exit 1)", message)
                self.assertIn(str(error_log.resolve()), message)
                self.assertEqual(kwargs.get("severity"), "error")
                self.assertTrue(error_log.exists())
                text = error_log.read_text()
                self.assertIn("parse error", text)
                self.assertIn("kept warning", text)
                self.assertNotIn(
                    "elaborating", str(app.query_one("#status").content)
                )

    async def test_a_non_backend_failure_is_reported(self) -> None:
        old = _worker_design("old_out")
        candidate = Manifest(sources=("a.sv",), name="live")
        app = TrenApp(old, settings=Config(), manifest=candidate)
        app.last_warnings = ["live warning"]
        notes = []
        app.notify = lambda message, **kwargs: notes.append((message, kwargs))

        def fake(manifest: Manifest, warnings_out: list[str]) -> Design:
            warnings_out.append("candidate warning")
            raise OSError("slang-hier: not found")

        app.elaborator = fake
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app.elaborate_candidate(candidate))
            await _wait_for(pilot, lambda: app.elaborating is None)

            self.assertIs(app.design, old)
            self.assertEqual(app.last_warnings, ["live warning"])
            self.assertIn("slang-hier: not found", app.last_error or "")
            self.assertEqual(notes[0][1].get("severity"), "error")
            self.assertIn("slang-hier: not found", notes[0][0])


if __name__ == "__main__":
    unittest.main()
