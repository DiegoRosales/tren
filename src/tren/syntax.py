"""Framework-agnostic source tokenizer for the RTL source pane.

The tokenizer finds comment spans on one line and reports whether a block
comment continues into the next line. It keeps no Rich or Textual types so
the ratatui target can reuse it.
"""

from __future__ import annotations

from collections.abc import Sequence

COMMENT = "comment"

Span = tuple[int, int, str]


def tokenize_line(
    line: str, in_block_comment: bool = False
) -> tuple[tuple[Span, ...], bool]:
    """Return the comment spans on ``line`` and the block-comment state.

    Each span is ``(start, end, kind)`` with a half-open range. The state is
    True when a ``/*`` block comment stays open at the end of the line.
    """
    spans: list[Span] = []
    index = 0
    length = len(line)
    if in_block_comment:
        end = line.find("*/")
        if end == -1:
            if length:
                spans.append((0, length, COMMENT))
            return tuple(spans), True
        spans.append((0, end + 2, COMMENT))
        index = end + 2
    in_string = False
    while index < length:
        char = line[index]
        if in_string:
            if char == "\\":
                index += 2
            elif char == '"':
                in_string = False
                index += 1
            else:
                index += 1
            continue
        if char == '"':
            in_string = True
            index += 1
        elif line.startswith("//", index):
            spans.append((index, length, COMMENT))
            return tuple(spans), False
        elif line.startswith("/*", index):
            end = line.find("*/", index + 2)
            if end == -1:
                spans.append((index, length, COMMENT))
                return tuple(spans), True
            spans.append((index, end + 2, COMMENT))
            index = end + 2
        else:
            index += 1
    return tuple(spans), False


def line_start_states(lines: Sequence[str]) -> tuple[bool, ...]:
    """Block-comment state at the start of each line in ``lines``."""
    states: list[bool] = []
    in_block_comment = False
    for line in lines:
        states.append(in_block_comment)
        _, in_block_comment = tokenize_line(line, in_block_comment)
    return tuple(states)
