"""Unit tests for the framework-agnostic RTL comment tokenizer."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren.syntax import COMMENT, line_start_states, tokenize_line  # noqa: E402


class TokenizeLineTests(unittest.TestCase):
    def test_plain_code_has_no_spans(self) -> None:
        self.assertEqual(
            tokenize_line("logic [3:0] x = 4'b0000;"), ((), False)
        )

    def test_line_comment_covers_the_rest_of_the_line(self) -> None:
        line = "// whole line comment"
        self.assertEqual(
            tokenize_line(line), (((0, len(line), COMMENT),), False)
        )

    def test_trailing_line_comment_starts_at_the_marker(self) -> None:
        line = "assign x = y; // note"
        start = line.index("//")
        self.assertEqual(
            tokenize_line(line), (((start, len(line), COMMENT),), False)
        )

    def test_block_comment_on_one_line(self) -> None:
        line = "logic a; /* note */ logic b;"
        start = line.index("/*")
        end = line.index("*/") + 2
        self.assertEqual(
            tokenize_line(line), (((start, end, COMMENT),), False)
        )

    def test_multiple_block_comments_on_one_line(self) -> None:
        line = "/* a */ x /* b */"
        self.assertEqual(
            tokenize_line(line),
            (((0, 7, COMMENT), (10, 17, COMMENT)), False),
        )

    def test_block_comment_state_carries_across_lines(self) -> None:
        states = line_start_states(
            [
                "module m; /* open",
                "  still block",
                "  end */ logic x; // trailing",
                "logic y;",
            ]
        )
        self.assertEqual(states, (False, True, True, False))

    def test_open_block_comment_runs_to_the_end_of_the_line(self) -> None:
        line = "  /* start"
        self.assertEqual(
            tokenize_line(line), (((2, len(line), COMMENT),), True)
        )

    def test_closed_block_comment_keeps_the_code_after_it(self) -> None:
        line = "  end */ logic x; // trailing"
        close = line.index("*/") + 2
        trailing = line.index("//")
        self.assertEqual(
            tokenize_line(line, True),
            (((0, close, COMMENT), (trailing, len(line), COMMENT)), False),
        )

    def test_empty_line_inside_a_block_comment_stays_open(self) -> None:
        self.assertEqual(tokenize_line("", True), ((), True))

    def test_comment_markers_inside_strings_are_ignored(self) -> None:
        for line in (
            'string s = "// not a comment";',
            'string s = "/* not a comment */";',
        ):
            with self.subTest(line=line):
                self.assertEqual(tokenize_line(line), ((), False))

    def test_escaped_quote_does_not_end_the_string(self) -> None:
        line = 'string s = "a \\" // still a string"; // real'
        start = line.rindex("//")
        self.assertEqual(
            tokenize_line(line), (((start, len(line), COMMENT),), False)
        )

    def test_an_attribute_is_not_a_comment(self) -> None:
        line = "(* keep *) logic x;"
        self.assertEqual(tokenize_line(line), ((), False))

    def test_markers_inside_other_comments_do_not_start_new_ones(self) -> None:
        self.assertEqual(
            tokenize_line("// /* not a block"),
            (((0, len("// /* not a block"), COMMENT),), False),
        )
        line = "/* // not a line */ x"
        self.assertEqual(
            tokenize_line(line), (((0, line.index("*/") + 2, COMMENT),), False)
        )


if __name__ == "__main__":
    unittest.main()
