"""Unit tests for the TREN design file (`.tren.toml`).

The file is the live manifest in TOML: a read after a write must give the
same Manifest. Paths on disk are relative to the design file, or to the
directory its optional `root` key names, so the file and the RTL keep one
layout.

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren.designfile import (  # noqa: E402
    DESIGN_SUFFIX,
    DesignDigest,
    check_design_file_target,
    design_file_root,
    design_file_top,
    is_design_file,
    load_manifest,
    read_design_file,
    write_design_file,
)
from tren.manifest import Manifest  # noqa: E402


def _full_manifest() -> Manifest:
    return Manifest(
        name="demo",
        sources=("rtl/top.sv", "lib/cell.sv"),
        incdirs=("inc", "lib", "rtl"),
        defines=(("SYNTHESIS", "1"), ("WIDTH", "16")),
        params=(("DEPTH", "8"),),
        top="dut",
        blackboxes=("vendor.*", "sram_*"),
        slang_flags=("--allow-use-before-declare", "--timescale=1ns/1ps"),
        yosys_flags=("-DSYNTHESIS",),
        frontend="verilog",
    )


class DesignFileDetectTests(unittest.TestCase):
    def test_a_design_file_name_ends_with_the_suffix(self) -> None:
        self.assertTrue(is_design_file("design.tren.toml"))
        self.assertTrue(is_design_file(Path("/a/b/design.tren.toml")))
        self.assertFalse(is_design_file("design.toml"))
        self.assertFalse(is_design_file("design.f"))
        self.assertFalse(is_design_file("manifest.json"))

    def test_the_bare_suffix_is_the_project_config_file(self) -> None:
        self.assertFalse(is_design_file(".tren.toml"))
        self.assertFalse(is_design_file(Path("/a/b/.tren.toml")))

    def test_existence_is_not_required(self) -> None:
        self.assertTrue(is_design_file("/nonexistent/design.tren.toml"))


class DesignFileRoundTripTests(unittest.TestCase):
    def test_every_field_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = _full_manifest()
            path = write_design_file(manifest, "design.tren.toml", root)
            self.assertEqual(path, (root / "design.tren.toml").resolve())
            self.assertEqual(read_design_file(path, root=root), manifest)

    def test_a_path_with_a_space_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(
                name="space demo",
                sources=("my rtl/top file.sv",),
                incdirs=("my inc", "my rtl"),
                defines=(("WIDTH", "16"),),
                params=(("DEPTH", "8"),),
                top="memory_top",
            )
            path = write_design_file(manifest, "my lists/design.tren.toml", root)
            text = path.read_text()
            self.assertIn('"../my rtl/top file.sv"', text)
            self.assertIn('"../my inc"', text)
            self.assertEqual(read_design_file(path, root=root), manifest)

    def test_paths_are_relative_to_the_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = write_design_file(
                _full_manifest(), "lists/design.tren.toml", root
            )
            text = path.read_text()
            self.assertIn('"../rtl/top.sv"', text)
            self.assertIn('"../lib/cell.sv"', text)
            self.assertIn('"../inc"', text)
            self.assertNotIn(str(root), text)

    def test_a_base_makes_the_write_root_relative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = write_design_file(
                _full_manifest(),
                "lists/design.tren.toml",
                root,
                base=root,
            )
            text = path.read_text()
            self.assertIn('"rtl/top.sv"', text)
            self.assertIn('"lib/cell.sv"', text)
            self.assertIn('"inc"', text)
            self.assertNotIn('"../rtl/top.sv"', text)

    def test_a_base_outside_the_file_names_the_anchor(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            tempfile.TemporaryDirectory() as outside,
        ):
            root = Path(td)
            path = write_design_file(
                _full_manifest(),
                Path(outside) / "draft.tren.toml",
                root,
                base=root,
            )
            text = path.read_text()

            self.assertIn(
                f"# TREN design file. Paths are relative to {root}.", text
            )
            self.assertNotIn("Reopen with", text)
            self.assertEqual(
                read_design_file(path, root=root, base=root),
                _full_manifest(),
            )

    def test_a_base_makes_the_read_root_relative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "lists" / "draft.tren.toml"
            path.parent.mkdir()
            path.write_text(
                'sources = ["rtl/top.sv"]\nincdirs = ["inc"]\n'
            )

            manifest = read_design_file(path, root=root, base=root)

            self.assertEqual(manifest.sources, ("rtl/top.sv",))
            self.assertEqual(manifest.incdirs, ("inc",))

    def test_an_absolute_source_comes_back_root_relative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = root.parent / "shared.sv"
            manifest = Manifest(sources=(str(outside),), incdirs=(str(root),))
            path = write_design_file(manifest, "design.tren.toml", root)
            read = read_design_file(path, root=root)
            self.assertEqual(
                read.sources, (os.path.relpath(outside, root),)
            )
            self.assertEqual(read.incdirs, (".",))

    def test_a_non_ascii_value_round_trips_as_an_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(
                name="\u00fcmlaut", sources=("rtl/\u00fc.sv",)
            )
            path = write_design_file(manifest, "design.tren.toml", root)
            text = path.read_text()
            self.assertTrue(text.isascii())
            self.assertIn("\\u00fcmlaut", text)
            self.assertIn('"rtl/\\u00fc.sv"', text)
            self.assertEqual(read_design_file(path, root=root), manifest)

    def test_an_astral_value_round_trips_as_an_upper_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(sources=("proj \U0001F680/top.sv",))
            path = write_design_file(manifest, "design.tren.toml", root)
            text = path.read_text()
            self.assertTrue(text.isascii())
            self.assertIn('"proj \\U0001f680/top.sv"', text)
            self.assertNotIn("\\ud83d", text.lower())
            self.assertEqual(read_design_file(path, root=root), manifest)


class DesignFileDigestTests(unittest.TestCase):
    def test_a_digest_sees_new_bytes_with_the_same_size_and_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text("sources = [\"a.sv\"]\n")
            first = DesignDigest.read(path)
            before = path.stat()
            path.write_text("sources = [\"b.sv\"]\n")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            second = DesignDigest.read(path)

            self.assertEqual(first.size, second.size)
            self.assertEqual(first.mtime_ns, second.mtime_ns)
            self.assertNotEqual(first.sha256, second.sha256)
            self.assertFalse(first.matches(second))

    def test_a_digest_matches_the_same_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text('sources = ["a.sv"]\n')
            first = DesignDigest.read(path)
            second = DesignDigest.read(path)
            self.assertTrue(first.matches(second))
            self.assertFalse(first.matches(None))

    def test_a_digest_from_bytes_hashes_those_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text('sources = ["a.sv"]\n')
            data = path.read_bytes()
            first = DesignDigest.of_bytes(data, path)
            second = DesignDigest.read(path)
            self.assertTrue(first.matches(second))

    def test_the_read_can_use_supplied_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text('top = "alu"\nsources = ["a.sv"]\n')
            data = path.read_bytes()
            path.write_text('sources = ["b.sv"]\n')

            manifest = read_design_file(path, root=root, data=data)

            self.assertEqual(manifest.sources, ("a.sv",))
            self.assertEqual(manifest.top, "alu")
            self.assertEqual(design_file_top(path, data=data), "alu")


class DesignFileRootTests(unittest.TestCase):
    def test_no_root_key_names_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.tren.toml"
            path.write_text('sources = ["a.sv"]\n')
            self.assertIsNone(design_file_root(path))

    def test_a_relative_root_resolves_from_the_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            path = root / "design.tren.toml"
            path.write_text('root = "src"\nsources = ["a.sv"]\n')

            self.assertEqual(design_file_root(path), root / "src")
            self.assertEqual(
                read_design_file(path, root=root).sources, ("src/a.sv",)
            )

    def test_an_absolute_root_anchors_the_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = root / "project"
            (project / "rtl").mkdir(parents=True)
            design = root / "config" / "design.tren.toml"
            design.parent.mkdir()
            design.write_text(
                f'root = "{project}"\nsources = ["rtl/top.sv"]\n'
            )

            self.assertEqual(design_file_root(design), project)
            self.assertEqual(
                read_design_file(design, root=root).sources,
                ("project/rtl/top.sv",),
            )

    def test_the_root_key_wins_over_the_file_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config = root / "config"
            config.mkdir()
            design = config / "design.tren.toml"
            design.write_text('root = ".."\nsources = ["rtl/top.sv"]\n')

            manifest = read_design_file(design, root=root)

            self.assertEqual(manifest.sources, ("rtl/top.sv",))

    def test_an_explicit_base_wins_over_the_root_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "other").mkdir()
            design = root / "design.tren.toml"
            design.write_text('root = "other"\nsources = ["a.sv"]\n')

            manifest = read_design_file(design, root=root, base=root)

            self.assertEqual(manifest.sources, ("a.sv",))

    def test_a_wrong_root_type_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.tren.toml"
            path.write_text("root = 3\n")
            with self.assertRaises(ValueError) as caught:
                design_file_root(path)
            self.assertIn("root", str(caught.exception))

    def test_an_empty_root_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.tren.toml"
            path.write_text('root = ""\n')
            with self.assertRaises(ValueError) as caught:
                design_file_root(path)
            self.assertIn("empty", str(caught.exception))

    def test_a_root_that_is_not_a_directory_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "design.tren.toml"
            path.write_text('root = "missing"\n')
            with self.assertRaises(ValueError) as caught:
                design_file_root(path)
            self.assertIn("root", str(caught.exception))

    def test_a_written_root_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(
                name="demo", sources=("rtl/top.sv",), incdirs=("rtl",)
            )
            path = write_design_file(
                manifest,
                "config/design.tren.toml",
                root,
                design_root=root,
            )
            text = path.read_text()

            self.assertIn('root = ".."', text)
            self.assertIn('sources = ["rtl/top.sv"]', text)
            self.assertEqual(design_file_root(path), root)
            self.assertEqual(read_design_file(path, root=root), manifest)

    def test_a_root_at_the_file_directory_is_written_as_a_dot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = write_design_file(
                Manifest(sources=("a.sv",)),
                "design.tren.toml",
                root,
                design_root=root,
            )

            self.assertIn('root = "."', path.read_text())
            self.assertEqual(
                read_design_file(path, root=root), Manifest(sources=("a.sv",))
            )

    def test_a_write_without_a_design_root_omits_the_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = write_design_file(
                Manifest(sources=("a.sv",)), "d.tren.toml", root
            )
            self.assertNotIn("root =", path.read_text())


class DesignFileTopTests(unittest.TestCase):
    def test_the_named_top(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text('top = "alu"\n')
            self.assertEqual(design_file_top(path), "alu")

    def test_an_omitted_top_is_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text('sources = ["a.sv"]\n')
            self.assertIsNone(design_file_top(path))

    def test_a_wrong_top_type_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text("top = 3\n")
            with self.assertRaises(ValueError) as caught:
                design_file_top(path)
            self.assertIn("top", str(caught.exception))


class DesignFileWriteErrorTests(unittest.TestCase):
    def test_a_surrogate_code_point_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            with self.assertRaises(ValueError) as caught:
                write_design_file(
                    Manifest(sources=("a\ud800b.sv",)), path, root
                )
            self.assertIn("surrogate", str(caught.exception))
            self.assertIn("U+D800", str(caught.exception))
            self.assertFalse(path.exists())


class DesignFileShapeTests(unittest.TestCase):
    def test_the_defined_table_and_parameter_table(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            text = write_design_file(
                _full_manifest(), "design.tren.toml", root
            ).read_text()
            self.assertIn(
                '[defines]\n"SYNTHESIS" = "1"\n"WIDTH" = "16"', text
            )
            self.assertIn('[params]\n"DEPTH" = "8"', text)

    def test_empty_tables_are_omitted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            text = write_design_file(
                Manifest(sources=("a.sv",)), "design.tren.toml", root
            ).read_text()
            self.assertNotIn("[defines]", text)
            self.assertNotIn("[params]", text)

    def test_arrays_are_inline_or_multiline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            text = write_design_file(
                Manifest(
                    sources=("a.sv", "b.sv", "c.sv"),
                    incdirs=("rtl",),
                ),
                "design.tren.toml",
                root,
            ).read_text()
            self.assertIn('incdirs = ["rtl"]', text)
            self.assertIn('sources = [\n  "a.sv",\n  "b.sv",\n  "c.sv",\n]', text)
            self.assertIn("yosys_flags = []", text)
            self.assertIn("blackboxes = []", text)

    def test_a_non_ascii_file_name_keeps_an_ascii_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(sources=("a.sv",))
            path = write_design_file(
                manifest, "dise\u00f1o.tren.toml", root
            )
            text = path.read_text()
            self.assertTrue(text.isascii())
            self.assertIn("tren open dise\\u00f1o.tren.toml", text)
            self.assertEqual(read_design_file(path, root=root), manifest)

    def test_the_header_names_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            text = write_design_file(
                Manifest(), "alu_top.tren.toml", root
            ).read_text()
            self.assertTrue(
                text.startswith(
                    "# TREN design file. Reopen with: "
                    "tren open alu_top.tren.toml\n"
                )
            )

    def test_a_duplicate_define_keeps_the_last_value(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = Manifest(
                defines=(("WIDTH", "8"), ("WIDTH", "16")),
                params=(("DEPTH", "4"), ("DEPTH", "8")),
            )
            path = write_design_file(manifest, "design.tren.toml", root)
            text = path.read_text()
            self.assertEqual(text.count('"WIDTH"'), 1)
            self.assertIn('"WIDTH" = "16"', text)
            self.assertIn('"DEPTH" = "8"', text)

    def test_a_minimal_file_takes_the_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "minimal.tren.toml"
            path.write_text('sources = ["a.sv"]\n')
            self.assertEqual(
                read_design_file(path, root=root),
                Manifest(sources=("a.sv",)),
            )


class DesignFileErrorTests(unittest.TestCase):
    def _read(self, text: str) -> ValueError:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.tren.toml"
            path.write_text(text)
            with self.assertRaises(ValueError) as caught:
                read_design_file(path, root=root)
            self.assertIn(str(path), str(caught.exception))
            return caught.exception

    def test_an_unknown_key_names_the_key(self) -> None:
        error = self._read('colour = "red"\n')
        self.assertIn("colour", str(error))

    def test_a_wrong_array_type_names_the_key(self) -> None:
        error = self._read('sources = "x"\n')
        self.assertIn("sources", str(error))

    def test_a_wrong_scalar_type_names_the_key(self) -> None:
        error = self._read("top = 3\n")
        self.assertIn("top", str(error))

    def test_a_wrong_table_value_names_the_table(self) -> None:
        error = self._read("[defines]\nA = 1\n")
        self.assertIn("defines", str(error))

    def test_a_bad_frontend_is_rejected(self) -> None:
        error = self._read('frontend = "vivado"\n')
        self.assertIn("frontend", str(error))

    def test_malformed_toml_is_reported(self) -> None:
        error = self._read("sources = [\n")
        self.assertIn("invalid TOML", str(error))


class LoadManifestTests(unittest.TestCase):
    def test_a_design_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = _full_manifest()
            path = write_design_file(manifest, "design.tren.toml", root)
            self.assertEqual(load_manifest(path, root=root), manifest)

    def test_the_bare_tren_toml_name_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(ValueError) as caught:
                load_manifest(root / ".tren.toml", root=root)
            message = str(caught.exception)
            self.assertIn(".tren.toml", message)
            self.assertIn("project configuration file", message)

    def test_a_json_manifest_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "manifest.json"
            path.write_text("{}")
            with self.assertRaises(ValueError) as caught:
                load_manifest(path, root=root)
            message = str(caught.exception)
            self.assertIn(str(path), message)
            self.assertIn("JSON manifests are not supported", message)

    def test_any_other_name_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "design.toml"
            path.write_text("sources = []\n")
            with self.assertRaises(ValueError) as caught:
                load_manifest(path, root=root)
            message = str(caught.exception)
            self.assertIn(str(path), message)
            self.assertIn(DESIGN_SUFFIX, message)


class OutNameTests(unittest.TestCase):
    def test_a_named_design_file_is_accepted(self) -> None:
        check_design_file_target("design.tren.toml")
        check_design_file_target("/a/b/other.tren.toml")

    def test_a_json_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            check_design_file_target("design.json")
        message = str(caught.exception)
        self.assertIn("design.json", message)
        self.assertIn("JSON manifests are not supported", message)

    def test_the_bare_config_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            check_design_file_target(".tren.toml")
        self.assertIn("project configuration file", str(caught.exception))

    def test_a_foreign_suffix_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            check_design_file_target("design.toml")
        self.assertIn(".tren.toml", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
