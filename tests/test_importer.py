"""Unit tests for the manifest importer. Parser is pure text.

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren.designfile import read_design_file, write_design_file  # noqa: E402
from tren.importer import (  # noqa: E402
    IMPORT_SLANG_FLAGS,
    add_sources,
    import_manifest,
    import_sources,
    main as importer_main,
    parse_define,
    parse_filelist,
    parse_param,
    resolve_source,
)
from tren.manifest import Manifest  # noqa: E402


class ParseFilelistTests(unittest.TestCase):
    def test_sources_defines_incdirs(self) -> None:
        sources, incdirs, defines, params, warnings = parse_filelist(
            "// demo filelist\n"
            "-D DEMODEF=1\n"
            "+incdir+../rtl\n"
            "demo.sv\n"
            "sub/deep.sv\n"
        )
        self.assertEqual(sources, ["demo.sv", "sub/deep.sv"])
        self.assertEqual(incdirs, ["../rtl"])
        self.assertEqual(defines, [("DEMODEF", "1")])
        self.assertEqual(params, [])
        self.assertEqual(warnings, [])

    def test_define_without_value_defaults_to_1(self) -> None:
        _, _, defines, _, _ = parse_filelist("-D NOSCALE\n-D FOO=2\n")
        self.assertEqual(sorted(defines), [("FOO", "2"), ("NOSCALE", "1")])

    def test_space_and_joined_forms(self) -> None:
        sources, incdirs, _, _, _ = parse_filelist(
            "-I inc -Iinc2\n--include-directory inc3\ntop.sv \"with space.sv\""
        )
        self.assertEqual(incdirs, ["inc", "inc2", "inc3"])
        self.assertEqual(sources, ["top.sv", "with space.sv"])

    def test_unknown_option_warns_not_dies(self) -> None:
        *_, warnings = parse_filelist("-v\n-v full\n-xvf\n")
        self.assertGreaterEqual(len(warnings), 3)

    def test_trailing_comment_stripped(self) -> None:
        sources, _, _, _, _ = parse_filelist("demo.sv // the design\n")
        self.assertEqual(sources, ["demo.sv"])

    def test_define_values(self) -> None:
        _, _, defines, _, _ = parse_filelist("-D A\n-D B=2\n+define+C=x\n")
        self.assertEqual(sorted(defines), [("A", "1"), ("B", "2"), ("C", "x")])

    def test_parameter_override_is_consumed(self) -> None:
        sources, _, _, params, warnings = parse_filelist(
            "-G WIDTH=16\n-G DEPTH=4\ntop.sv\n"
        )
        self.assertEqual(sources, ["top.sv"])
        self.assertEqual(params, [("WIDTH", "16"), ("DEPTH", "4")])
        self.assertEqual(warnings, [])

    def test_joined_parameter_override(self) -> None:
        _, _, _, params, _ = parse_filelist("-GWIDTH=16\n")
        self.assertEqual(params, [("WIDTH", "16")])

    def test_malformed_parameter_override_raises(self) -> None:
        for text in ("-G WIDTH\n", "-G =16\n", "-G WIDTH=\n", "-G\n"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "parameter"):
                parse_filelist(text)

    def test_parameter_value_must_be_one_token(self) -> None:
        with self.assertRaisesRegex(ValueError, "whitespace"):
            parse_param("WIDTH=8 + 2")


class ParseDefineTests(unittest.TestCase):
    def test_no_value_means_one(self) -> None:
        self.assertEqual(parse_define("SYNTHESIS"), ("SYNTHESIS", "1"))

    def test_value_and_empty_value(self) -> None:
        self.assertEqual(parse_define("WIDTH=16"), ("WIDTH", "16"))
        self.assertEqual(parse_define("EMPTY="), ("EMPTY", "1"))

    def test_malformed_define_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "define"):
            parse_define("=1")
        with self.assertRaisesRegex(ValueError, "whitespace"):
            parse_define("FOO=a b")
        with self.assertRaisesRegex(ValueError, "';'"):
            parse_define("FOO=a;b")


class ImportSourcesTests(unittest.TestCase):
    def test_explicit_sources_keep_order_and_derive_incdirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rtl" / "sub").mkdir(parents=True)
            first = root / "rtl" / "b.sv"
            second = root / "rtl" / "a.sv"
            third = root / "rtl" / "sub" / "c.sv"
            for path in (first, second, third):
                path.write_text("")
            m = import_sources([str(first), str(second), str(third)], root=root)
            self.assertEqual(
                m.sources, ("rtl/b.sv", "rtl/a.sv", "rtl/sub/c.sv")
            )
            self.assertEqual(m.incdirs, ("rtl", "rtl/sub"))
            self.assertEqual(m.name, root.name)
            self.assertEqual(m.top, "top")
            self.assertEqual(m.slang_flags, IMPORT_SLANG_FLAGS)

    def test_explicit_sources_name_and_top(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            m = import_sources(
                [str(source)], root=root, name="custom", top="dut"
            )
            self.assertEqual(m.name, "custom")
            self.assertEqual(m.top, "dut")

    def test_explicit_sources_store_parameter_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            m = import_sources(
                [str(source)], root=root, params=[("WIDTH", "16")]
            )
            self.assertEqual(m.params, (("WIDTH", "16"),))

    def test_missing_source_is_skipped_with_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            present = root / "present.sv"
            present.write_text("")
            missing = root / "missing.sv"
            warnings: list[str] = []
            m = import_sources(
                [str(missing), str(present)],
                root=root,
                warnings_out=warnings,
            )
            self.assertEqual(m.sources, ("present.sv",))
            self.assertTrue(
                any("skipping missing source file" in w for w in warnings),
                warnings,
            )

    def test_all_missing_sources_raise(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "no source files remain"):
                import_sources([str(Path(td) / "missing.sv")], root=td)

    def test_empty_list_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least one source"):
            import_sources([], root=".")


class AddSourcesTests(unittest.TestCase):
    def test_appends_in_order_and_keeps_every_other_field(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rtl").mkdir()
            (root / "lib").mkdir()
            (root / "rtl" / "top.sv").write_text("")
            (root / "rtl" / "new.sv").write_text("")
            (root / "lib" / "extra.v").write_text("")
            manifest = Manifest(
                name="demo",
                sources=("rtl/top.sv",),
                incdirs=("rtl",),
                defines=(("SYNTHESIS", "1"),),
                params=(("WIDTH", "16"),),
                top="dut",
                blackboxes=("vendor.*",),
                slang_flags=("--timescale=1ns/1ps",),
                yosys_flags=("-DSYNTHESIS",),
                frontend="slang",
            )
            warnings: list[str] = []
            result = add_sources(
                manifest,
                ["rtl/new.sv", "lib/extra.v"],
                root=root,
                warnings_out=warnings,
            )
            self.assertEqual(
                result.sources,
                ("rtl/top.sv", "rtl/new.sv", "lib/extra.v"),
            )
            self.assertEqual(result.incdirs, ("lib", "rtl"))
            self.assertEqual(result.name, "demo")
            self.assertEqual(result.defines, (("SYNTHESIS", "1"),))
            self.assertEqual(result.params, (("WIDTH", "16"),))
            self.assertEqual(result.top, "dut")
            self.assertEqual(result.blackboxes, ("vendor.*",))
            self.assertEqual(result.slang_flags, ("--timescale=1ns/1ps",))
            self.assertEqual(result.yosys_flags, ("-DSYNTHESIS",))
            self.assertEqual(result.frontend, "slang")
            self.assertEqual(warnings, [])

    def test_accepts_one_path_as_a_string_or_a_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            for source in ("a.sv", root / "a.sv"):
                with self.subTest(source=type(source).__name__):
                    result = add_sources(Manifest(), source, root=root)
                    self.assertEqual(result.sources, ("a.sv",))

    def test_existing_source_is_a_no_op_with_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            manifest = Manifest(sources=("a.sv",))
            warnings: list[str] = []
            result = add_sources(
                manifest, [str(root / "a.sv")], root=root,
                warnings_out=warnings,
            )
            self.assertIs(result, manifest)
            self.assertTrue(
                any("source already in the manifest" in w for w in warnings),
                warnings,
            )

    def test_missing_file_warns_and_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(sources=("a.sv",))
            warnings: list[str] = []
            result = add_sources(
                manifest, ["missing.sv"], root=root,
                warnings_out=warnings,
            )
            self.assertIs(result, manifest)
            self.assertTrue(
                any("skipping missing source file" in w for w in warnings),
                warnings,
            )

    def test_unsupported_suffix_warns_and_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("")
            manifest = Manifest(sources=("a.sv",))
            warnings: list[str] = []
            result = add_sources(
                manifest, ["notes.txt"], root=root,
                warnings_out=warnings,
            )
            self.assertIs(result, manifest)
            self.assertTrue(
                any("skipping unsupported source file" in w for w in warnings),
                warnings,
            )

    def test_directory_is_reported_as_not_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "folder.sv").mkdir()
            manifest = Manifest(sources=("a.sv",))
            warnings: list[str] = []
            result = add_sources(
                manifest, ["folder.sv"], root=root,
                warnings_out=warnings,
            )
            self.assertIs(result, manifest)
            self.assertTrue(
                any("skipping source that is not a file" in w for w in warnings),
                warnings,
            )

    def test_relative_paths_resolve_from_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rtl").mkdir()
            (root / "rtl" / "a.sv").write_text("")
            result = add_sources(
                Manifest(sources=("rtl/top.sv",)),
                ["rtl/a.sv"],
                root=root,
            )
            self.assertEqual(result.sources, ("rtl/top.sv", "rtl/a.sv"))

    def test_path_outside_root_keeps_a_relative_form(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as other:
            root = Path(td)
            outside = Path(other) / "outside.sv"
            outside.write_text("")
            result = add_sources(
                Manifest(sources=("a.sv",)),
                [str(outside)],
                root=root,
            )
            stored = result.sources[-1]
            self.assertTrue(stored.startswith(".."), stored)
            self.assertEqual((root / stored).resolve(), outside.resolve())


class ResolveSourceTests(unittest.TestCase):
    """One path check shared by the modal and add_sources."""

    def test_a_relative_path_resolves_from_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rtl").mkdir()
            source = root / "rtl" / "a.sv"
            source.write_text("")
            self.assertEqual(
                resolve_source("rtl/a.sv", root=root), source.resolve()
            )

    def test_a_path_accepts_a_tilde(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "a.sv"
            source.write_text("")
            with mock.patch.dict(
                "os.environ", {"HOME": td}, clear=False
            ):
                self.assertEqual(
                    resolve_source("~/a.sv", root=Path("/elsewhere")),
                    source.resolve(),
                )

    def test_a_missing_file_names_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError) as caught:
                resolve_source("missing.sv", root=Path(td))
            self.assertEqual(
                str(caught.exception), "missing source file: missing.sv"
            )

    def test_a_directory_names_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "folder.sv").mkdir()
            with self.assertRaises(ValueError) as caught:
                resolve_source("folder.sv", root=Path(td))
            self.assertEqual(
                str(caught.exception), "source that is not a file: folder.sv"
            )

    def test_an_unsupported_suffix_names_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "notes.txt").write_text("")
            with self.assertRaises(ValueError) as caught:
                resolve_source("notes.txt", root=Path(td))
            self.assertEqual(
                str(caught.exception),
                "unsupported source file: notes.txt",
            )


class ImportCliFileListTests(unittest.TestCase):
    def test_cli_writes_a_design_file_from_file_option(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a, b = root / "a.sv", root / "b.sv"
            a.write_text("")
            b.write_text("")
            out = root / "design.tren.toml"
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = importer_main(
                    ["-f", str(a), "-f", str(b), "--out", str(out), "--top", "dut"]
                )
            self.assertEqual(code, 0)
            written = read_design_file(out, root=root)
            self.assertEqual(written.sources, ("a.sv", "b.sv"))
            self.assertEqual(written.top, "dut")
            self.assertIn("format=files", stdout.getvalue())

    def test_cli_writes_the_default_design_file_for_a_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "rtl"
            target.mkdir()
            (target / "top.sv").write_text("module top; endmodule\n")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = importer_main([str(target), "--top", "top"])
            self.assertEqual(code, 0)
            out = target / "design.tren.toml"
            self.assertTrue(out.is_file())
            written = read_design_file(out, root=target)
            self.assertEqual(written.sources, ("top.sv",))

    def test_cli_writes_the_default_design_file_for_a_filelist_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "rtl"
            target.mkdir()
            (target / "top.sv").write_text("module top; endmodule\n")
            (target / "sources.f").write_text("top.sv\n")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = importer_main([str(target), "--top", "top"])
            self.assertEqual(code, 0)
            out = target / "design.tren.toml"
            self.assertTrue(out.is_file())
            self.assertEqual(
                import_manifest(target, root=root).sources, ("rtl/top.sv",)
            )

    def test_cli_writes_the_default_design_file_in_an_out_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out_dir = root / "build"
            out_dir.mkdir()
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = importer_main(
                    [str(source), "--out", str(out_dir), "--top", "dut"]
                )
            self.assertEqual(code, 0)
            out = out_dir / "design.tren.toml"
            self.assertTrue(out.is_file())
            self.assertEqual(read_design_file(out, root=root).top, "dut")

    def test_cli_rejects_a_json_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.json"
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main([str(source), "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn(str(out), stderr.getvalue())
            self.assertIn("JSON manifests are not supported", stderr.getvalue())
            self.assertFalse(out.exists())

    def test_cli_rejects_a_json_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "manifest.json"
            target.write_text("{}")
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main([str(target)])
            self.assertEqual(code, 2)
            self.assertIn(str(target), stderr.getvalue())
            self.assertIn("JSON manifests are not supported", stderr.getvalue())

    def test_cli_writes_a_design_file_for_a_tren_toml_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.tren.toml"
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = importer_main(
                    [str(source), "--out", str(out), "--top", "dut"]
                )
            self.assertEqual(code, 0)
            self.assertIn("wrote design file", stdout.getvalue())
            written = read_design_file(out, root=Path.cwd())
            self.assertEqual(written.top, "dut")
            self.assertEqual(len(written.sources), 1)
            self.assertEqual(
                (Path.cwd() / written.sources[0]).resolve(), source.resolve()
            )

    def test_cli_refuses_the_bare_project_config_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / ".tren.toml"
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main([str(source), "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("project configuration file", stderr.getvalue())
            self.assertFalse(out.exists())

    def test_cli_refuses_a_design_file_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "design.tren.toml"
            target.write_text('sources = ["a.sv"]\n')
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main([str(target)])
            self.assertEqual(code, 2)
            self.assertIn("tren open", stderr.getvalue())
            self.assertEqual(target.read_text(), 'sources = ["a.sv"]\n')

    def test_cli_rejects_overrides_for_a_design_file_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "rtl"
            target.mkdir()
            (target / "design.tren.toml").write_text(
                'sources = ["top.sv"]\n'
            )
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main([str(target), "--top", "other"])
            self.assertEqual(code, 2)
            self.assertIn("only apply when importing", stderr.getvalue())
            self.assertEqual(
                sorted(p.name for p in target.iterdir()),
                ["design.tren.toml"],
            )

    def test_cli_warns_about_a_missing_file_and_keeps_the_rest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            present = root / "present.sv"
            present.write_text("")
            out = root / "design.tren.toml"
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main(
                    ["-f", str(root / "missing.sv"), "-f", str(present),
                     "--out", str(out)]
                )
            self.assertEqual(code, 0)
            written = read_design_file(out, root=root)
            self.assertEqual(written.sources, ("present.sv",))
            self.assertIn("skipping missing source file", stderr.getvalue())

    def test_cli_reports_all_missing_sources_without_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main(
                    ["-f", str(root / "missing.sv"),
                     "--out", str(root / "design.tren.toml")]
                )
            self.assertEqual(code, 2)
            self.assertIn("no source files remain", stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())

    def test_cli_rejects_a_target_with_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "rtl"
            target.mkdir()
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                importer_main([str(target), "-f", "a.sv"])
            self.assertEqual(exc.exception.code, 2)

    def test_cli_rejects_format_with_files(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            importer_main(["-f", "a.sv", "--format", "f"])
        self.assertEqual(exc.exception.code, 2)

    def test_cli_writes_parameter_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.tren.toml"
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = importer_main(
                    ["-f", str(source), "-G", "WIDTH=16", "--out", str(out)]
                )
            self.assertEqual(code, 0)
            self.assertEqual(
                read_design_file(out, root=root).params, (("WIDTH", "16"),)
            )
            self.assertIn("param WIDTH=16", stdout.getvalue())

    def test_cli_writes_defines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.tren.toml"
            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = importer_main(
                    ["-f", str(source), "-D", "SYNTHESIS", "-D", "WIDTH=16",
                     "--out", str(out)]
                )
            self.assertEqual(code, 0)
            self.assertEqual(
                read_design_file(out, root=root).defines,
                (("SYNTHESIS", "1"), ("WIDTH", "16")),
            )
            self.assertIn("define SYNTHESIS=1", stdout.getvalue())
            self.assertIn("define WIDTH=16", stdout.getvalue())

    def test_cli_duplicate_define_keeps_last_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.tren.toml"
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main(
                    ["-f", str(source), "-D", "FOO=1", "-D", "FOO=2",
                     "--out", str(out)]
                )
            self.assertEqual(code, 0)
            self.assertEqual(
                read_design_file(out, root=root).defines, (("FOO", "2"),)
            )
            self.assertIn("macro FOO is defined more than once", stderr.getvalue())

    def test_cli_rejects_a_malformed_define(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            importer_main(["-f", "a.sv", "-D", "=1"])
        self.assertEqual(exc.exception.code, 2)

    def test_cli_duplicate_parameter_keeps_last_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "a.sv"
            source.write_text("")
            out = root / "design.tren.toml"
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = importer_main(
                    ["-f", str(source), "-G", "WIDTH=8", "-G", "WIDTH=16",
                     "--out", str(out)]
                )
            self.assertEqual(code, 0)
            self.assertEqual(
                read_design_file(out, root=root).params, (("WIDTH", "16"),)
            )
            self.assertIn("defined more than once", stderr.getvalue())

    def test_cli_rejects_a_malformed_parameter(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            importer_main(["-f", "a.sv", "-G", "WIDTH"])
        self.assertEqual(exc.exception.code, 2)

    def test_cli_requires_a_target_or_file(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            importer_main([])
        self.assertEqual(exc.exception.code, 2)


class ImportManifestTests(unittest.TestCase):
    def _tree(self) -> tuple[Path, Path]:
        td = tempfile.mkdtemp(prefix="tren-import-")
        root = Path(td)
        (root / "rtl").mkdir()
        (root / "rtl" / "top.sv").write_text("module top;\nendmodule\n")
        (root / "rtl" / "sub").mkdir()
        (root / "rtl" / "sub" / "leaf.sv").write_text("")
        (root / "rtl" / "notes.txt").write_text("x")
        return td, root

    def test_dir_without_filelist_scans_sv(self) -> None:
        _, root = self._tree()
        m = import_manifest(root / "rtl", root=root)
        self.assertEqual(m.sources, ("rtl/sub/leaf.sv", "rtl/top.sv"))
        self.assertEqual(m.top, "top")

    def test_single_file(self) -> None:
        _, root = self._tree()
        m = import_manifest(root / "rtl" / "top.sv", root=root)
        self.assertEqual(m.sources, ("rtl/top.sv",))
        self.assertEqual(m.name, "top")

    def test_a_design_file_target_is_rejected(self) -> None:
        _, root = self._tree()
        for name in ("design.tren.toml", ".tren.toml"):
            with self.subTest(name=name):
                target = root / name
                target.write_text('sources = ["rtl/top.sv"]\n')
                with self.assertRaises(ValueError) as caught:
                    import_manifest(target, root=root)
                message = str(caught.exception)
                self.assertIn("tren open", message)
                self.assertIn("--out <name>.tren.toml", message)

    def test_sibling_include_dir_becomes_incdir(self) -> None:
        """A `` `include `` next to its source needs no manual incdir."""
        _, root = self._tree()
        (root / "rtl" / "defs.svh").write_text("`define FOO 1\n")
        (root / "rtl" / "top.sv").write_text(
            "`include \"defs.svh\"\nmodule top;\nendmodule\n"
        )
        m = import_manifest(root / "rtl", root=root)
        self.assertIn("rtl", m.incdirs)
        self.assertNotIn("defs.svh", m.sources)

    def test_root_source_dir_becomes_dot_incdir(self) -> None:
        """Slang does not search the cwd, so a root source records
        ``.`` and a root header resolves from a subdirectory source."""
        _, root = self._tree()
        (root / "root.sv").write_text("module root; endmodule\n")
        m = import_manifest(root, root=root)
        self.assertIn(".", m.incdirs)

    def test_dir_name_default(self) -> None:
        _, root = self._tree()
        self.assertEqual(import_manifest(root / "rtl", root=root).name, "rtl")

    def test_dir_with_one_design_file_returns_its_manifest(self) -> None:
        _, root = self._tree()
        manifest = Manifest(
            name="alu",
            sources=("rtl/top.sv", "rtl/sub/leaf.sv"),
            incdirs=("inc", "rtl", "rtl/sub"),
            defines=(("SYNTHESIS", "1"),),
            params=(("WIDTH", "16"),),
            top="dut",
        )
        write_design_file(
            manifest, root / "rtl" / "design.tren.toml", root
        )
        m = import_manifest(root / "rtl", root=root)
        self.assertEqual(m, manifest)
        self.assertEqual(m.top, "dut")
        self.assertIn("inc", m.incdirs)
        self.assertEqual(m.defines, (("SYNTHESIS", "1"),))
        self.assertEqual(m.params, (("WIDTH", "16"),))

    def test_dir_with_two_design_files_raises(self) -> None:
        _, root = self._tree()
        for name in ("a", "b"):
            (root / "rtl" / f"{name}.tren.toml").write_text(
                'sources = ["top.sv"]\n'
            )
        with self.assertRaises(ValueError) as caught:
            import_manifest(root / "rtl", root=root)
        message = str(caught.exception)
        self.assertIn("multiple design files found", message)
        self.assertIn("a.tren.toml", message)
        self.assertIn("b.tren.toml", message)
        self.assertIn("pass one explicitly", message)

    def test_dir_with_a_design_file_and_a_filelist_uses_the_design_file(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "design.tren.toml").write_text(
            'sources = ["top.sv"]\n'
        )
        (root / "rtl" / "list.f").write_text("sub/leaf.sv\n")
        m = import_manifest(root / "rtl", root=root)
        self.assertEqual(m.sources, ("rtl/top.sv",))

    def test_dir_with_only_the_bare_config_file_still_scans(self) -> None:
        _, root = self._tree()
        (root / "rtl" / ".tren.toml").write_text("not a design file\n")
        m = import_manifest(root / "rtl", root=root)
        self.assertEqual(m.sources, ("rtl/sub/leaf.sv", "rtl/top.sv"))
        self.assertEqual(m.name, "rtl")

    def test_dir_with_a_design_file_rejects_cli_overrides(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "design.tren.toml").write_text(
            'sources = ["top.sv"]\n'
        )
        cases = {
            "name": {"name": "other"},
            "top": {"top": "other"},
            "defines": {"defines": [("SYNTHESIS", "1")]},
            "params": {"params": [("WIDTH", "16")]},
        }
        for label, options in cases.items():
            with self.subTest(option=label):
                with self.assertRaises(ValueError) as caught:
                    import_manifest(root / "rtl", root=root, **options)
                self.assertIn(
                    "only apply when importing", str(caught.exception)
                )

    def test_dir_with_single_filelist_is_file_relative(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "list.f").write_text(
            "-D DEMO=1\n+incdir+inc\ntop.sv sub/leaf.sv\n"
        )
        (root / "rtl" / "inc").mkdir()
        m = import_manifest(root / "rtl", root=root)
        self.assertEqual(m.sources, ("rtl/top.sv", "rtl/sub/leaf.sv"))
        # explicit +incdir+ is kept, and the source directories are
        # added on top (yosys needs them spelled out as -I)
        self.assertEqual(m.incdirs, ("rtl", "rtl/inc", "rtl/sub"))
        self.assertEqual(m.defines, (("DEMO", "1"),))

    def test_filelist_parameters_merge_with_the_cli(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "list.f").write_text(
            "-G WIDTH=16\n-G DEPTH=4\ntop.sv\n"
        )
        warnings: list[str] = []
        m = import_manifest(
            root / "rtl",
            root=root,
            params=[("WIDTH", "32"), ("EXTRA", "1")],
            warnings_out=warnings,
        )
        self.assertEqual(m.params, (("WIDTH", "32"), ("DEPTH", "4"), ("EXTRA", "1")))
        self.assertTrue(
            any("parameter WIDTH is defined more than once" in w for w in warnings),
            warnings,
        )

    def test_filelist_duplicate_parameter_keeps_last_and_warns(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "list.f").write_text(
            "-G WIDTH=8\n-G WIDTH=16\ntop.sv\n"
        )
        warnings: list[str] = []
        m = import_manifest(root / "rtl", root=root, warnings_out=warnings)
        self.assertEqual(m.params, (("WIDTH", "16"),))
        self.assertTrue(
            any("parameter WIDTH is defined more than once" in w for w in warnings),
            warnings,
        )

    def test_filelist_defines_merge_with_the_cli(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "list.f").write_text(
            "-D FILE=1\n+define+PLUS=2\ntop.sv\n"
        )
        warnings: list[str] = []
        m = import_manifest(
            root / "rtl",
            root=root,
            defines=[("FILE", "3"), ("CLI", "4")],
            warnings_out=warnings,
        )
        self.assertEqual(m.defines, (("FILE", "3"), ("PLUS", "2"), ("CLI", "4")))
        self.assertTrue(
            any("macro FILE is defined more than once" in w for w in warnings),
            warnings,
        )

    def test_multiple_filelists_raise(self) -> None:
        _, root = self._tree()
        (root / "rtl" / "a.f").write_text("top.sv\n")
        (root / "rtl" / "b.f").write_text("top.sv\n")
        with self.assertRaises(ValueError):
            import_manifest(root / "rtl", root=root)

    def test_design_file_roundtrip(self) -> None:
        _, root = self._tree()
        m = import_manifest(root / "rtl", root=root)
        path = write_design_file(m, root / "design.tren.toml", root)
        self.assertEqual(read_design_file(path, root=root), m)

    def test_missing_target_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            import_manifest("/nonexistent/tren", root="/")

    def test_import_writes_slang_tolerance_flags(self) -> None:
        """A fresh import is openable: the slang tolerances travel with it."""
        _, root = self._tree()
        (root / "rtl" / "list.f").write_text("top.sv\n")
        for target in (root / "rtl", root / "rtl" / "top.sv", root / "rtl" / "list.f"):
            with self.subTest(target=target.name):
                m = import_manifest(target, root=root)
                self.assertEqual(m.slang_flags, IMPORT_SLANG_FLAGS)
                self.assertIn("--allow-use-before-declare", m.slang_flags)
                self.assertIn("--timescale=1ns/1ps", m.slang_flags)
                self.assertIn("-Wno-redefinition", m.slang_flags)
                # survives the design file roundtrip the elaborator reads
                path = write_design_file(
                    m, root / "design.tren.toml", root
                )
                self.assertEqual(
                    read_design_file(path, root=root).slang_flags,
                    m.slang_flags,
                )


if __name__ == "__main__":
    unittest.main()