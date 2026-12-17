"""The design manifest - what TREN elaborates.

A hand-written, checkable-in record (sources/incdirs/defines/params/top/
blackboxes/frontend). Importers write one into a .tren.toml design file; the
elaborator consumes one; the on-disk cache is keyed by it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

FRONTENDS = ("auto", "verilog", "slang")
"""yosys frontends the netlist pass can use.

``auto`` runs ``read_verilog`` and falls back to ``read_slang`` when the
design uses a SystemVerilog construct that ``read_verilog`` cannot parse.
"""


@dataclass(frozen=True)
class Manifest:
    name: str = "design"
    sources: tuple[str, ...] = ()
    incdirs: tuple[str, ...] = ()
    defines: tuple[tuple[str, str], ...] = ()  # (name, value)
    params: tuple[tuple[str, str], ...] = ()  # (name, value) top-level overrides
    top: str = "top"
    blackboxes: tuple[str, ...] = ()  # globs/user cuts
    slang_flags: tuple[str, ...] = ()  # extra slang-hier/slang args
    yosys_flags: tuple[str, ...] = ()  # extra read_verilog args
    frontend: str = "auto"  # auto, verilog or slang

    def defines_map(self) -> dict[str, str]:
        return dict(self.defines)

    def params_map(self) -> dict[str, str]:
        return dict(self.params)

    def duplicate_params(self) -> dict[str, str]:
        """Parameter names that occur more than once, with the last value."""
        counts: dict[str, int] = {}
        for name, _ in self.params:
            counts[name] = counts.get(name, 0) + 1
        values = self.params_map()
        return {name: values[name] for name, count in counts.items() if count > 1}

    def duplicate_defines(self) -> dict[str, str]:
        """Macro names that occur more than once, with the last value."""
        counts: dict[str, int] = {}
        for name, _ in self.defines:
            counts[name] = counts.get(name, 0) + 1
        values = self.defines_map()
        return {name: values[name] for name, count in counts.items() if count > 1}

    # ---- stable bytes for cache keys -----------------------------------

    def canonical_bytes(self) -> bytes:
        """Deterministic representation for hashing.

        Sources keep their order: a later source can use a macro that an
        earlier one defines, so a reorder is a different elaboration input.
        """
        return json.dumps(
            {
                "name": self.name,
                "sources": list(self.sources),
                "incdirs": sorted(self.incdirs),
                "defines": sorted(self.defines),
                "params": sorted(self.params),
                "top": self.top,
                "blackboxes": sorted(self.blackboxes),
                "slang_flags": sorted(self.slang_flags),
                "yosys_flags": sorted(self.yosys_flags),
                "frontend": self.frontend,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()