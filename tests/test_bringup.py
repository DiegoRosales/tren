"""Unit tests for the one-command bringup.

``tren open <target>`` must import a source target (or read a manifest),
elaborate it in the same process, keep importer warnings visible, and only
write a manifest when ``--out`` asks for one. The bundled backends run only
in the acceptance test at the bottom (gated on the dev shell).

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren import __main__ as cli  # noqa: E402
from tren.bringup import (  # noqa: E402
    _load_request,
    is_manifest_target,
    load_target,
    main,
    opened_design_file,
    opened_design_root,
    run_tui,
)
from tren.config import Config  # noqa: E402
from tren.designfile import read_design_file, write_design_file  # noqa: E402
from tren.elaborate import elaborate  # noqa: E402
from tren.importer import import_manifest, import_sources  # noqa: E402
from tren.ir import Design  # noqa: E402
from tren.manifest import Manifest  # noqa: E402
from tren.recent import RecentStore, entry_from_project  # noqa: E402
from tren.session import Project  # noqa: E402
from tren.welcome import LaunchRequest  # noqa: E402

REPO = Path(__file__).resolve().parents[1]

NEEDS_BACKENDS = unittest.skipUnless(
    __import__("shutil").which("yosys")
    and __import__("shutil").which("slang-hier")
    and __import__("shutil").which("slang"),
    "requires the nix dev shell (yosys/slang on PATH)",
)


class TargetDispatchTests(unittest.TestCase):
    def test_manifest_target_is_a_json_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest = Path(td) / "manifest.json"
            manifest.write_text("{}")
            self.assertTrue(is_manifest_target(manifest))
            self.assertFalse(is_manifest_target(Path(td)))

    def test_a_design_file_name_is_a_manifest_target(self) -> None:
        self.assertTrue(is_manifest_target(Path("design.tren.toml")))
        self.assertFalse(is_manifest_target(Path("design.f")))

    def test_a_design_file_is_read_not_imported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            write_design_file(
                Manifest(name="hand", sources=("a.sv",)), path, root
            )
            design = Design(top="hand")
            with mock.patch(
                "tren.bringup.import_manifest",
                side_effect=AssertionError("must not import a design file"),
            ), mock.patch("tren.bringup.elaborate", return_value=design):
                manifest, got = load_target(path, root=root)
            self.assertEqual(manifest.name, "hand")
            self.assertEqual(manifest.sources, ("a.sv",))
            self.assertIs(got, design)

    def test_a_directory_with_one_design_file_names_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design = root / "design.tren.toml"
            design.write_text('sources = ["a.sv"]\n')
            self.assertEqual(opened_design_file(root), design.resolve())

    def test_a_rooted_design_file_names_its_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            design = root / "config" / "design.tren.toml"
            design.write_text('root = ".."\nsources = ["a.sv"]\n')
            self.assertEqual(opened_design_root(design), root.resolve())
            self.assertEqual(opened_design_root(root / "config"), root.resolve())

    def test_a_design_file_without_a_root_names_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design = root / "design.tren.toml"
            design.write_text('sources = ["a.sv"]\n')
            self.assertIsNone(opened_design_root(design))

    def test_a_source_target_names_no_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "a.sv"
            source.write_text("")
            self.assertIsNone(opened_design_root(source))

    def test_a_directory_without_one_design_file_names_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(opened_design_file(root))
            (root / ".tren.toml").write_text("not a design file\n")
            self.assertIsNone(opened_design_file(root))
            (root / "a.tren.toml").write_text('sources = ["a.sv"]\n')
            (root / "b.tren.toml").write_text('sources = ["b.sv"]\n')
            self.assertIsNone(opened_design_file(root))

    def test_a_directory_with_an_xpr_names_no_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.xpr").write_text("<Project/>\n")
            (root / "design.tren.toml").write_text('sources = ["a.sv"]\n')
            self.assertIsNone(opened_design_file(root))

    def test_a_filelist_and_a_source_file_name_no_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            filelist = root / "design.f"
            filelist.write_text("a.sv\n")
            source = root / "a.sv"
            source.write_text("")
            self.assertIsNone(opened_design_file(filelist))
            self.assertIsNone(opened_design_file(source))

    def test_manifest_target_is_read_not_imported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "manifest.json"
            path.write_text(Manifest(name="hand", sources=("a.sv",)).to_json())
            design = Design(top="hand")
            with mock.patch(
                "tren.bringup.import_manifest",
                side_effect=AssertionError("must not import a manifest"),
            ), mock.patch("tren.bringup.elaborate", return_value=design) as build:
                manifest, got = load_target(path, root=root)
            self.assertEqual(manifest.name, "hand")
            self.assertIs(got, design)
            build.assert_called_once()

    def test_source_target_is_imported_and_not_written(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            design = Design(top="top")
            with mock.patch("tren.bringup.elaborate", return_value=design):
                manifest, _ = load_target(root, root=root)
            self.assertEqual(manifest.sources, ("a.sv",))
            self.assertEqual(manifest.top, "top")
            self.assertFalse((root / "manifest.json").exists())

    def test_out_writes_the_imported_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / "build" / "design.json"
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                load_target(root, root=root, out=out)
            written = Manifest.read(out)
            self.assertEqual(written.sources, ("a.sv",))

    def test_out_directory_receives_manifest_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / "build"
            out.mkdir()
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                load_target(root, root=root, out=out)
            self.assertEqual(Manifest.read(out / "manifest.json").sources, ("a.sv",))

    def test_out_with_the_design_suffix_writes_a_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / "design.tren.toml"
            with mock.patch(
                "tren.bringup.elaborate", return_value=Design(top="top")
            ):
                manifest, _ = load_target(root, root=root, out=out)
            self.assertEqual(read_design_file(out, root=root), manifest)

    def test_out_with_the_bare_config_name_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / ".tren.toml"
            with mock.patch(
                "tren.bringup.elaborate", return_value=Design(top="top")
            ):
                with self.assertRaises(ValueError) as caught:
                    load_target(root, root=root, out=out)
            self.assertIn("project configuration file", str(caught.exception))
            self.assertFalse(out.exists())

    def test_a_file_list_out_with_the_design_suffix_writes_a_design_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / "design.tren.toml"
            with mock.patch(
                "tren.bringup.elaborate", return_value=Design(top="top")
            ):
                manifest, _ = load_target(
                    files=[str(root / "a.sv")], root=root, out=out
                )
            self.assertEqual(read_design_file(out, root=root), manifest)

    def test_file_list_is_imported_without_a_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "b.sv").write_text("module top; endmodule\n")
            (root / "a.sv").write_text("module leaf; endmodule\n")
            design = Design(top="top")
            with mock.patch("tren.bringup.elaborate", return_value=design):
                manifest, got = load_target(
                    files=[str(root / "b.sv"), str(root / "a.sv")],
                    root=root,
                    top="top",
                    defines=[("SYNTHESIS", "1")],
                    params=[("WIDTH", "16")],
                )
            self.assertEqual(
                manifest.sources, ("b.sv", "a.sv")
            )
            self.assertEqual(manifest.name, root.name)
            self.assertEqual(manifest.defines, (("SYNTHESIS", "1"),))
            self.assertEqual(manifest.params, (("WIDTH", "16"),))
            self.assertIs(got, design)

    def test_file_list_writes_the_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            out = root / "build" / "design.json"
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                load_target(files=[str(root / "a.sv")], root=root, out=out)
            self.assertEqual(Manifest.read(out).sources, ("a.sv",))

    def test_file_list_duplicate_parameter_keeps_last_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            warnings: list[str] = []
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                manifest, _ = load_target(
                    files=[str(root / "a.sv")],
                    root=root,
                    params=[("WIDTH", "8"), ("WIDTH", "16")],
                    warnings_out=warnings,
                )
            self.assertEqual(manifest.params, (("WIDTH", "16"),))
            self.assertTrue(
                any("parameter WIDTH is defined more than once" in w for w in warnings),
                warnings,
            )

    def test_file_list_duplicate_define_keeps_last_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            warnings: list[str] = []
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                manifest, _ = load_target(
                    files=[str(root / "a.sv")],
                    root=root,
                    defines=[("FOO", "1"), ("FOO", "2")],
                    warnings_out=warnings,
                )
            self.assertEqual(manifest.defines, (("FOO", "2"),))
            self.assertTrue(
                any("macro FOO is defined more than once" in w for w in warnings),
                warnings,
            )

    def test_missing_file_warns_and_keeps_the_rest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            warnings: list[str] = []
            design = Design(top="top")
            with mock.patch("tren.bringup.elaborate", return_value=design):
                manifest, got = load_target(
                    files=[str(root / "missing.sv"), str(root / "a.sv")],
                    root=root,
                    warnings_out=warnings,
                )
            self.assertEqual(manifest.sources, ("a.sv",))
            self.assertIs(got, design)
            self.assertTrue(
                any("skipping missing source file" in w for w in warnings),
                warnings,
            )

    def test_all_files_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaisesRegex(ValueError, "no source files remain"):
                load_target(files=[str(root / "missing.sv")], root=root)

    def test_target_with_files_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            with self.assertRaisesRegex(ValueError, "not both"):
                load_target(
                    root / "a.sv", files=[str(root / "a.sv")], root=root
                )

    def test_format_with_files_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            with self.assertRaisesRegex(ValueError, "does not apply"):
                load_target(files=[str(root / "a.sv")], root=root, fmt="f")

    def test_manifest_rejects_import_only_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "manifest.json"
            path.write_text(Manifest().to_json())
            with self.assertRaisesRegex(ValueError, "only apply when importing"):
                load_target(path, top="other")

    def test_manifest_rejects_parameter_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "manifest.json"
            path.write_text(Manifest().to_json())
            with self.assertRaisesRegex(ValueError, "only apply when importing"):
                load_target(path, params=[("WIDTH", "16")])

    def test_manifest_rejects_defines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "manifest.json"
            path.write_text(Manifest().to_json())
            with self.assertRaisesRegex(ValueError, "only apply when importing"):
                load_target(path, defines=[("SYNTHESIS", "1")])

    def test_manifest_duplicate_parameters_warn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "manifest.json"
            path.write_text(
                Manifest(params=(("W", "8"), ("W", "16"))).to_json()
            )
            warnings: list[str] = []
            with mock.patch(
                "tren.bringup.elaborate", return_value=Design(top="top")
            ):
                manifest, _ = load_target(path, root=root, warnings_out=warnings)
            self.assertEqual(manifest.params, (("W", "16"),))
            self.assertTrue(
                any("parameter W is defined more than once" in w for w in warnings),
                warnings,
            )

    def test_manifest_duplicate_defines_warn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "manifest.json"
            path.write_text(
                Manifest(defines=(("W", "8"), ("W", "16"))).to_json()
            )
            warnings: list[str] = []
            with mock.patch(
                "tren.bringup.elaborate", return_value=Design(top="top")
            ):
                manifest, _ = load_target(path, root=root, warnings_out=warnings)
            self.assertEqual(manifest.defines, (("W", "16"),))
            self.assertTrue(
                any("macro W is defined more than once" in w for w in warnings),
                warnings,
            )


class WarningTests(unittest.TestCase):
    def test_importer_warnings_reach_the_caller(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sources.f").write_text("--unknown-option\n")
            (root / "a.sv").write_text("module top; endmodule\n")
            warnings: list[str] = []
            with mock.patch("tren.bringup.elaborate", return_value=Design(top="top")):
                load_target(root, root=root, warnings_out=warnings)
            self.assertTrue(any("unknown" in w for w in warnings), warnings)

    def test_warnings_print_when_the_backend_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("module top; endmodule\n")
            failure = subprocess.CalledProcessError(
                1, ["yosys"], stderr="ERROR: bad design\n"
            )
            log_path = root / "tren_error.log"
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch("tren.bringup.load_target") as load:
                def fake_load(*args, warnings_out=None, **kwargs):
                    warnings_out.append("missing include")
                    raise failure
                load.side_effect = fake_load
                err = io.StringIO()
                with redirect_stderr(err):
                    code = main([
                        str(root),
                        "--error-log", str(log_path),
                        "--nolog",
                    ])
            self.assertEqual(code, 1)
            self.assertIn("missing include", err.getvalue())
            self.assertIn("yosys failed", err.getvalue())
            self.assertIn("full log:", err.getvalue())
            log = log_path.read_text(encoding="utf-8")
            self.assertIn("ERROR: bad design", log)
            self.assertIn("missing include", log)
            self.assertIn("yosys", log)

    def test_missing_target_reports_without_a_traceback(self) -> None:
        err = io.StringIO()
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = main(["/nonexistent/tren-target", "--nolog"])
        self.assertEqual(code, 2)
        self.assertIn("tren: no such file or directory", err.getvalue())


class SubcommandTests(unittest.TestCase):
    def test_open_verb_dispatches_to_bringup(self) -> None:
        with mock.patch("tren.bringup.main", return_value=0) as run:
            code = cli.main(["open", "rtl", "--top", "foo"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["rtl", "--top", "foo"], prog="tren open")

    def test_leading_nolog_reaches_the_command(self) -> None:
        with mock.patch("tren.bringup.main", return_value=0) as run:
            code = cli.main(["--nolog", "open", "rtl"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["--nolog", "rtl"], prog="tren open")

    def test_leading_log_option_reaches_the_command(self) -> None:
        with mock.patch("tren.elaborate.main", return_value=0) as run:
            code = cli.main(["--log", "run.log", "elaborate", "m.json"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["--log", "run.log", "m.json"])

    def test_leading_log_equals_form_reaches_the_command(self) -> None:
        with mock.patch("tren.stubs.main", return_value=0) as run:
            code = cli.main(["--log=run.log", "stub", "m.json"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["--log=run.log", "m.json"])

    def test_leading_log_timestamp_option_reaches_the_command(self) -> None:
        with mock.patch("tren.elaborate.main", return_value=0) as run:
            code = cli.main(["--enable-log-ts", "elaborate", "m.json"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["--enable-log-ts", "m.json"])

    def test_leading_log_without_a_path_is_rejected(self) -> None:
        err = io.StringIO()
        with mock.patch("tren.bringup.main", return_value=0) as run, redirect_stderr(
            err
        ):
            code = cli.main(["--log"])
        self.assertEqual(code, 2)
        run.assert_not_called()
        self.assertIn("--log needs a path", err.getvalue())

    def test_a_target_alone_is_not_a_command(self) -> None:
        err = io.StringIO()
        with mock.patch("tren.bringup.main", return_value=0) as run, redirect_stderr(
            err
        ):
            code = cli.main(["rtl"])
        self.assertEqual(code, 2)
        run.assert_not_called()
        self.assertIn("unknown command: rtl", err.getvalue())
        self.assertIn("tren --help", err.getvalue())

    def test_no_command_opens_welcome_when_a_tui_is_possible(self) -> None:
        with mock.patch(
            "tren.__main__.can_run_tui", return_value=True
        ), mock.patch("tren.bringup.main", return_value=0) as run:
            code = cli.main([])
        self.assertEqual(code, 0)
        run.assert_called_once_with([], prog="tren")

    def test_no_command_passes_the_leading_log_option_to_welcome(self) -> None:
        with mock.patch(
            "tren.welcome.can_run_tui", return_value=True
        ), mock.patch("tren.bringup.main", return_value=0) as run:
            code = cli.main(["--nolog"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["--nolog"], prog="tren")

    def test_no_command_without_a_tui_prints_usage(self) -> None:
        stdout = io.StringIO()
        with mock.patch(
            "tren.welcome.can_run_tui", return_value=False
        ), mock.patch("tren.bringup.main") as run, redirect_stdout(stdout):
            code = cli.main([])
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertIn("usage: tren <command>", stdout.getvalue())


def _loaded(config: Config):
    from tren.config import ConfigFiles, LoadedConfig, OPTIONS

    values = {
        option.key: getattr(config, option.field) for option in OPTIONS
    }
    origins = {option.key: "default" for option in OPTIONS}
    files = ConfigFiles(system=Path("/nonexistent"), user=Path("/nonexistent"), project=None)
    return LoadedConfig(config=config, values=values, origins=origins, files=files)


class LaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch("tren.bringup.record_open")
        self.record = patcher.start()
        self.addCleanup(patcher.stop)

    def test_main_opens_the_tui_on_the_loaded_design(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        settings = Config()
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(settings)
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
            io.StringIO()
        ):
            code = main(["a.sv", "--nolog"])
        self.assertEqual(code, 0)
        launch.assert_called_once()
        self.assertIs(launch.call_args.args[0], design)
        self.assertIs(launch.call_args.args[2], settings)

    def test_main_passes_the_session_state_to_the_tui(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "design.json"
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
                io.StringIO()
            ):
                code = main(["a.sv", "--out", str(out), "--nolog"])
            self.assertEqual(code, 0)
            kwargs = launch.call_args.kwargs
            self.assertIs(kwargs["manifest"], manifest)
            self.assertEqual(kwargs["manifest_path"], out.resolve())
            self.assertEqual(kwargs["cache"], Path(Config().cache_dir).resolve())

    def test_main_passes_a_design_file_out_as_the_design_path(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "design.tren.toml"
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
                io.StringIO()
            ):
                code = main(["a.sv", "--out", str(out), "--nolog"])
            self.assertEqual(code, 0)
            kwargs = launch.call_args.kwargs
            self.assertIs(kwargs["manifest"], manifest)
            self.assertEqual(kwargs["design_path"], out.resolve())
            self.assertIsNone(kwargs["manifest_path"])

    def test_main_passes_the_opened_design_file(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("top.sv",))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.tren.toml"
            path.write_text('sources = ["top.sv"]\n')
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ) as load, mock.patch(
                "tren.bringup.run_tui"
            ) as launch, redirect_stdout(io.StringIO()):
                code = main([str(path), "--nolog"])
            self.assertEqual(code, 0)
            load.assert_called_once()
            kwargs = launch.call_args.kwargs
            self.assertEqual(kwargs["design_path"], path.resolve())
            self.assertIsNone(kwargs["manifest_path"])

    def test_a_filelist_target_is_still_imported(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("top.sv",))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.f"
            path.write_text("top.sv\n")
            stdout = io.StringIO()
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ) as load, mock.patch(
                "tren.bringup.run_tui"
            ) as launch, redirect_stdout(stdout):
                code = main([str(path), "--nolog"])
            self.assertEqual(code, 0)
            load.assert_called_once()
            self.assertIn("imported 1 source(s)", stdout.getvalue())
            self.assertIsNone(launch.call_args.kwargs["design_path"])

    def test_main_passes_a_directory_design_path(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design_file = root / "design.tren.toml"
            design_file.write_text('sources = ["a.sv"]\n')
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ) as load, mock.patch(
                "tren.bringup.run_tui"
            ) as launch, redirect_stdout(io.StringIO()):
                code = main([str(root), "--nolog"])
            self.assertEqual(code, 0)
            load.assert_called_once()
            kwargs = launch.call_args.kwargs
            self.assertEqual(kwargs["design_path"], design_file.resolve())
            self.assertIsNone(kwargs["manifest_path"])

    def test_a_json_manifest_target_names_no_design_file(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.json"
            path.write_text("{}")
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
                io.StringIO()
            ):
                code = main([str(path), "--nolog"])
            self.assertEqual(code, 0)
            self.assertIsNone(launch.call_args.kwargs["design_path"])
            self.assertEqual(launch.call_args.kwargs["manifest_path"], path)

    def test_main_passes_the_opened_manifest_path(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.json"
            path.write_text("{}")
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target", return_value=(manifest, design)
            ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
                io.StringIO()
            ):
                code = main([str(path), "--nolog"])
            self.assertEqual(code, 0)
            self.assertEqual(launch.call_args.kwargs["manifest_path"], path)

    def test_main_passes_the_error_log_to_the_tui(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ), mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
            io.StringIO()
        ):
            code = main(["a.sv", "--error-log", "logs/fail.log", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(
            launch.call_args.kwargs["error_log"],
            Path("logs/fail.log").resolve(),
        )

    def test_run_tui_passes_the_session_state_to_the_app(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        settings = Config()
        with mock.patch("tren.tui.TrenApp") as app:
            run_tui(
                design,
                Path("/project"),
                settings,
                manifest=manifest,
                manifest_path=Path("/project/manifest.json"),
                design_path=Path("/project/design.tren.toml"),
                design_root=Path("/project"),
                cache=Path("/cache"),
            )
        app.assert_called_once_with(
            design,
            root=Path("/project"),
            settings=settings,
            manifest=manifest,
            manifest_path=Path("/project/manifest.json"),
            design_path=Path("/project/design.tren.toml"),
            design_root=Path("/project"),
            cache=Path("/cache"),
            error_log=None,
            request=None,
        )
        app.return_value.run.assert_called_once_with()

    def test_run_tui_passes_the_request_to_the_app(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        request = LaunchRequest(
            target=Path("/project/a.sv"), root=Path("/project")
        )
        with mock.patch("tren.tui.TrenApp") as app:
            run_tui(
                design,
                Path("/project"),
                Config(),
                manifest=manifest,
                request=request,
            )
        self.assertIs(app.call_args.kwargs["request"], request)
        app.return_value.run.assert_called_once_with()

    def test_main_passes_the_file_list_to_load_target(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv", "b.sv"))
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui"), redirect_stdout(
            io.StringIO()
        ):
            code = main(["-f", "a.sv", "-f", "b.sv", "--top", "top", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(load.call_args.args[0], None)
        self.assertEqual(load.call_args.kwargs["files"], ["a.sv", "b.sv"])

    def test_main_passes_parsed_parameter_overrides(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui"), redirect_stdout(
            io.StringIO()
        ):
            code = main(["-f", "a.sv", "-G", "WIDTH=16", "-G", "DEPTH=4", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(
            load.call_args.kwargs["params"],
            [("WIDTH", "16"), ("DEPTH", "4")],
        )

    def test_main_passes_parsed_defines(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui"), redirect_stdout(
            io.StringIO()
        ):
            code = main(["-f", "a.sv", "-D", "SYNTHESIS", "-D", "WIDTH=16", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(
            load.call_args.kwargs["defines"],
            [("SYNTHESIS", "1"), ("WIDTH", "16")],
        )

    def test_main_rejects_a_malformed_define(self) -> None:
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["-f", "a.sv", "-D", "=1"])
        self.assertEqual(exc.exception.code, 2)

    def test_main_rejects_a_malformed_parameter(self) -> None:
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["-f", "a.sv", "-G", "WIDTH"])
        self.assertEqual(exc.exception.code, 2)

    def test_main_rejects_a_target_with_files(self) -> None:
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["rtl", "-f", "a.sv"])
        self.assertEqual(exc.exception.code, 2)

    def test_main_requires_a_target_or_files(self) -> None:
        with mock.patch(
            "tren.bringup.can_run_tui", return_value=False
        ), mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main([])
        self.assertEqual(exc.exception.code, 2)

    def test_main_rejects_format_with_files(self) -> None:
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["-f", "a.sv", "--format", "f"])
        self.assertEqual(exc.exception.code, 2)

    def test_cache_dir_defaults_from_the_config(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config",
            return_value=_loaded(Config(cache_dir="config-cache")),
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui"), redirect_stdout(
            io.StringIO()
        ):
            code = main(["a.sv", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(
            load.call_args.kwargs["cache"], Path("config-cache").resolve()
        )

    def test_explicit_cache_overrides_the_config(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config",
            return_value=_loaded(Config(cache_dir="config-cache")),
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui"), redirect_stdout(
            io.StringIO()
        ):
            code = main(["a.sv", "--cache", "cli-cache", "--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(
            load.call_args.kwargs["cache"], Path("cli-cache").resolve()
        )

    def test_main_moves_to_the_design_root(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            project = Path(td) / "project"
            (project / "config").mkdir(parents=True)
            design_file = project / "config" / "design.tren.toml"
            design_file.write_text('root = ".."\nsources = ["a.sv"]\n')
            elsewhere = Path(td) / "elsewhere"
            elsewhere.mkdir()
            before = Path.cwd()
            try:
                os.chdir(elsewhere)
                with mock.patch(
                    "tren.bringup.load_config",
                    return_value=_loaded(Config()),
                ), mock.patch(
                    "tren.bringup.load_target",
                    return_value=(manifest, design),
                ) as load, mock.patch(
                    "tren.bringup.run_tui"
                ) as launch, redirect_stdout(io.StringIO()):
                    code = main([str(design_file), "--nolog"])

                self.assertEqual(code, 0)
                self.assertEqual(Path.cwd(), project.resolve())
                self.assertEqual(
                    load.call_args.kwargs["root"], project.resolve()
                )
                self.assertEqual(
                    launch.call_args.args[1], project.resolve()
                )
                self.assertEqual(
                    launch.call_args.kwargs["design_root"], project.resolve()
                )
                self.assertEqual(
                    launch.call_args.kwargs["design_path"],
                    design_file.resolve(),
                )
            finally:
                os.chdir(before)

    def test_main_keeps_the_working_directory_without_a_root(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            design_file = root / "design.tren.toml"
            design_file.write_text('sources = ["a.sv"]\n')
            before = Path.cwd()
            try:
                os.chdir(root)
                with mock.patch(
                    "tren.bringup.load_config",
                    return_value=_loaded(Config()),
                ), mock.patch(
                    "tren.bringup.load_target",
                    return_value=(manifest, design),
                ), mock.patch(
                    "tren.bringup.run_tui"
                ) as launch, redirect_stdout(io.StringIO()):
                    code = main([str(design_file), "--nolog"])

                self.assertEqual(code, 0)
                self.assertEqual(Path.cwd(), root)
                self.assertIsNone(launch.call_args.kwargs["design_root"])
            finally:
                os.chdir(before)

    def test_a_bad_design_root_stops_the_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            design_file = Path(td) / "design.tren.toml"
            design_file.write_text('root = "missing"\n')
            stderr = io.StringIO()
            with mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target"
            ) as load, redirect_stdout(
                io.StringIO()
            ), redirect_stderr(stderr):
                code = main([str(design_file), "--nolog"])
            self.assertEqual(code, 2)
            self.assertIn("root", stderr.getvalue())
            load.assert_not_called()

    def test_an_explicit_root_that_disagrees_warns(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            project = Path(td) / "project"
            (project / "config").mkdir(parents=True)
            design_file = project / "config" / "design.tren.toml"
            design_file.write_text('root = ".."\nsources = ["a.sv"]\n')
            elsewhere = Path(td) / "elsewhere"
            elsewhere.mkdir()
            before = Path.cwd()
            stderr = io.StringIO()
            try:
                with mock.patch(
                    "tren.bringup.load_config",
                    return_value=_loaded(Config()),
                ), mock.patch(
                    "tren.bringup.load_target",
                    return_value=(manifest, design),
                ) as load, mock.patch(
                    "tren.bringup.run_tui"
                ) as launch, redirect_stdout(
                    io.StringIO()
                ), redirect_stderr(stderr):
                    code = main(
                        [
                            str(design_file),
                            "--root",
                            str(elsewhere),
                            "--nolog",
                        ]
                    )

                self.assertEqual(code, 0)
                self.assertIn("wins over --root", stderr.getvalue())
                self.assertEqual(
                    load.call_args.kwargs["root"], project.resolve()
                )
                self.assertEqual(Path.cwd(), project.resolve())
                self.assertEqual(
                    launch.call_args.kwargs["design_root"], project.resolve()
                )
            finally:
                os.chdir(before)

    def test_a_failed_rooted_open_keeps_the_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = Path(td) / "project"
            (project / "config").mkdir(parents=True)
            design_file = project / "config" / "design.tren.toml"
            design_file.write_text('root = ".."\nsources = "x"\n')
            elsewhere = Path(td) / "elsewhere"
            elsewhere.mkdir()
            before = Path.cwd()
            try:
                os.chdir(elsewhere)
                with mock.patch(
                    "tren.bringup.load_config",
                    return_value=_loaded(Config()),
                ), redirect_stdout(io.StringIO()), redirect_stderr(
                    io.StringIO()
                ):
                    code = main([str(design_file), "--nolog"])

                self.assertEqual(code, 2)
                self.assertEqual(Path.cwd(), elsewhere)
            finally:
                os.chdir(before)

    def test_relative_command_paths_resolve_from_the_invocation(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch(
            "tren.bringup.load_target", return_value=(manifest, design)
        ) as load, mock.patch("tren.bringup.run_tui") as launch, redirect_stdout(
            io.StringIO()
        ):
            code = main(
                [
                    "a.sv",
                    "--out",
                    "out.tren.toml",
                    "--cache",
                    "cache",
                    "--error-log",
                    "errors.log",
                    "--nolog",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            load.call_args.kwargs["out"], Path("out.tren.toml").resolve()
        )
        self.assertEqual(
            load.call_args.kwargs["cache"], Path("cache").resolve()
        )
        self.assertEqual(
            launch.call_args.kwargs["error_log"], Path("errors.log").resolve()
        )

    def test_out_design_file_drops_the_input_design_root(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            project = Path(td) / "project"
            (project / "config").mkdir(parents=True)
            design_file = project / "config" / "design.tren.toml"
            design_file.write_text('root = ".."\nsources = ["a.sv"]\n')
            out = Path(td) / "out.tren.toml"
            before = Path.cwd()
            try:
                with mock.patch(
                    "tren.bringup.load_config",
                    return_value=_loaded(Config()),
                ), mock.patch(
                    "tren.bringup.load_target",
                    return_value=(manifest, design),
                ), mock.patch(
                    "tren.bringup.run_tui"
                ) as launch, redirect_stdout(io.StringIO()):
                    code = main(
                        [
                            str(design_file.parent),
                            "--out",
                            str(out),
                            "--nolog",
                        ]
                    )

                self.assertEqual(code, 0)
                self.assertIsNone(launch.call_args.kwargs["design_root"])
                self.assertEqual(
                    launch.call_args.kwargs["design_path"], out.resolve()
                )
            finally:
                os.chdir(before)


class NoTargetWelcomeTests(unittest.TestCase):
    def test_no_target_opens_welcome_on_a_tty(self) -> None:
        with mock.patch(
            "tren.bringup.can_run_tui", return_value=True
        ), mock.patch(
            "tren.bringup.load_config", return_value=_loaded(Config())
        ), mock.patch("tren.bringup.WelcomeApp") as app:
            app.return_value.run.return_value = None
            code = main(["--nolog"])
        self.assertEqual(code, 0)
        app.assert_called_once()
        self.assertEqual(app.call_args.kwargs["root"], Path.cwd())

    def test_a_welcome_request_loads_records_and_opens(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            request = LaunchRequest(
                target=Path(td) / "a.sv", root=Path(td)
            )
            with mock.patch(
                "tren.bringup.can_run_tui", return_value=True
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.WelcomeApp"
            ) as app, mock.patch(
                "tren.bringup.load_target",
                return_value=(manifest, design),
            ) as load, mock.patch(
                "tren.bringup.record_open"
            ) as record, mock.patch(
                "tren.bringup.run_tui"
            ) as launch, redirect_stdout(io.StringIO()):
                app.return_value.run.return_value = request
                code = main(["--nolog"])
        self.assertEqual(code, 0)
        load.assert_called_once()
        self.assertIsNone(load.call_args.kwargs["out"])
        record.assert_called_once_with(request)
        launch.assert_called_once()
        self.assertIs(launch.call_args.args[0], design)
        self.assertIs(launch.call_args.kwargs["request"], request)

    def test_a_welcome_request_does_not_apply_out(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "manifest.json"
            request = LaunchRequest(
                target=Path(td) / "a.sv", root=Path(td)
            )
            with mock.patch(
                "tren.bringup.can_run_tui", return_value=True
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.WelcomeApp"
            ) as app, mock.patch(
                "tren.bringup.load_target",
                return_value=(manifest, design),
            ) as load, mock.patch(
                "tren.bringup.record_open"
            ), mock.patch(
                "tren.bringup.run_tui"
            ), redirect_stdout(io.StringIO()):
                app.return_value.run.return_value = request
                code = main(["--out", str(out), "--nolog"])
        self.assertEqual(code, 0)
        self.assertIsNone(load.call_args.kwargs["out"])

    def test_a_failed_welcome_open_returns_to_the_screen(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            request = LaunchRequest(
                target=Path(td) / "gone.sv", root=Path(td)
            )
            with mock.patch(
                "tren.bringup.can_run_tui", return_value=True
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.WelcomeApp"
            ) as app, mock.patch(
                "tren.bringup.load_target",
                side_effect=ValueError("missing target"),
            ), mock.patch(
                "tren.bringup.record_open"
            ) as record, redirect_stderr(io.StringIO()), redirect_stdout(
                io.StringIO()
            ):
                app.return_value.run.side_effect = [request, None]
                code = main(["--nolog"])
        self.assertEqual(code, 0)
        self.assertEqual(app.call_count, 2)
        self.assertIn(
            "missing target", app.call_args_list[1].kwargs["error"]
        )
        record.assert_not_called()

    def test_a_backend_failure_returns_with_the_error_log_path(self) -> None:
        failure = subprocess.CalledProcessError(
            1, ["yosys"], stderr="ERROR: bad design\n"
        )
        log_path = Path("/tmp/opencode/tren_error.log")
        with tempfile.TemporaryDirectory() as td:
            request = LaunchRequest(
                target=Path(td) / "a.sv", root=Path(td)
            )
            with mock.patch(
                "tren.bringup.can_run_tui", return_value=True
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.WelcomeApp"
            ) as app, mock.patch(
                "tren.bringup.load_target", side_effect=failure
            ), mock.patch(
                "tren.bringup.write_error_log", return_value=log_path
            ), mock.patch(
                "tren.bringup.record_open"
            ) as record, redirect_stderr(io.StringIO()), redirect_stdout(
                io.StringIO()
            ):
                app.return_value.run.side_effect = [request, None]
                code = main(["--nolog"])
        self.assertEqual(code, 0)
        second = app.call_args_list[1].kwargs
        self.assertIn("yosys failed", second["error"])
        self.assertEqual(second["error_log"], log_path)
        record.assert_not_called()


class RecordingTests(unittest.TestCase):
    def test_a_successful_open_is_recorded(self) -> None:
        design = Design(top="top")
        manifest = Manifest(sources=("a.sv",))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "a.sv"
            target.write_text("module top; endmodule\n")
            recent = root / "state" / "recent.json"
            with mock.patch.dict(
                os.environ, {"TREN_RECENT_FILE": str(recent)}
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target",
                return_value=(manifest, design),
            ), mock.patch(
                "tren.bringup.run_tui"
            ), redirect_stdout(io.StringIO()):
                code = main([str(target), "--nolog"])
            entries = RecentStore(recent).load()
        self.assertEqual(code, 0)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].target, target.resolve())
        self.assertEqual(entries[0].root, Path.cwd().resolve())
        self.assertGreater(entries[0].opened, 0)

    def test_a_failed_open_is_not_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "a.sv"
            target.write_text("module top; endmodule\n")
            recent = root / "state" / "recent.json"
            with mock.patch.dict(
                os.environ, {"TREN_RECENT_FILE": str(recent)}
            ), mock.patch(
                "tren.bringup.load_config", return_value=_loaded(Config())
            ), mock.patch(
                "tren.bringup.load_target",
                side_effect=ValueError("cannot import"),
            ), redirect_stderr(io.StringIO()), redirect_stdout(
                io.StringIO()
            ):
                code = main([str(target), "--nolog"])
            self.assertEqual(code, 2)
            self.assertFalse(recent.exists())


@NEEDS_BACKENDS
class OneCommandEqualsTwoCommandTests(unittest.TestCase):
    """Layer 2: the composite result equals import-then-elaborate on tests/rtl/."""

    def test_rtl_directory(self) -> None:
        two_step = elaborate(
            import_manifest(REPO / "tests" / "rtl", root=REPO), REPO, cache=None
        )
        _, one_step = load_target(REPO / "tests" / "rtl", root=REPO, cache=None)
        self.assertEqual(one_step, two_step)


@NEEDS_BACKENDS
class RecentReopenTests(unittest.TestCase):
    """Layer 2: the row a live session writes reopens through the load path."""

    def test_a_written_design_file_entry_reopens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "counter.sv"
            source.write_text(
                (REPO / "docs" / "examples" / "one-file" / "counter.sv")
                .read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            manifest = import_sources(
                [str(source)], root=root, top="nibble_counter"
            )
            design_file = root / "counter.tren.toml"
            write_design_file(manifest, design_file, root)
            project = Project(
                manifest=manifest,
                design=Design(top="nibble_counter"),
                root=root,
                cache=root / "cache",
                design_path=design_file,
            )
            request = LaunchRequest.from_entry(entry_from_project(project))
            loaded, design = _load_request(
                request,
                args=argparse.Namespace(refresh=False, out=None),
                cache=root / "cache",
                warnings=[],
            )
        self.assertEqual(design.top, "nibble_counter")
        self.assertEqual(loaded.top, "nibble_counter")
        self.assertEqual(loaded.sources, manifest.sources)


if __name__ == "__main__":
    unittest.main()
