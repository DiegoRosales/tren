"""The TREN commands the command palette offers (`ctrl+p`).

The palette is textual's own `CommandPalette`. TREN adds one provider with one
row per `keys.COMMANDS` entry: the command name, then its key in a dim column.
Choosing a row runs the app action through `App.run_action`, so the action's
own `check_action` guard still applies.

This is not a second key map. `tests/test_tui.py` asserts that every key here
is the key of a `TrenApp` binding for the same action.
"""

from __future__ import annotations

from functools import partial

from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.content import Content
from textual.fuzzy import Matcher

from .keys import COMMANDS, CommandDoc

# The key column starts two cells after the longest command name.
KEY_COLUMN = max(len(doc.name) for doc in COMMANDS) + 2


def command_prompt(doc: CommandDoc, matcher: Matcher | None = None) -> Content:
    """One palette row: the name, padded, then the key in a dim style."""
    name = matcher.highlight(doc.name) if matcher is not None else Content(doc.name)
    padding = " " * (KEY_COLUMN - len(doc.name))
    return name + padding + Content.styled(doc.key, "dim")


class TrenCommands(Provider):
    """Offer the TREN actions in the command palette."""

    async def discover(self) -> Hits:
        for doc in COMMANDS:
            yield DiscoveryHit(
                command_prompt(doc),
                partial(self.app.run_action, doc.action),
                text=doc.name,
            )

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for doc in COMMANDS:
            score = matcher.match(doc.name)
            if score > 0:
                yield Hit(
                    score,
                    command_prompt(doc, matcher),
                    partial(self.app.run_action, doc.action),
                    text=doc.name,
                )
