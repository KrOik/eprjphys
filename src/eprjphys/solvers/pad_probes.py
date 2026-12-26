"""Explicit physical endpoints shared by read-only geometry and DC probes."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from functools import cached_property
from typing import Any

from eprjphys.core.ir import BoardGeometry, Component, Pad
from eprjphys.core.net_classification import paired_routing_nets

from .layout_copper import physical_lands

MAX_PAIRS = 64
MAX_PARTS = 32
DEFAULT_GRID_CELLS = 500_000
MAX_GRID_CELLS = 2_000_000


def number(value: Any, name: str, low: float, high: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not low <= value <= high
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number in [{low}, {high}].")
    return float(value)


def items(values: Any, name: str, limit: int) -> list:
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError(f"{name} must be an array of at most {limit} entries.")
    return values


def fields(row: Any, name: str, required: set[str], optional: tuple[str, ...] = ()) -> None:
    if (
        not isinstance(row, dict)
        or not required <= row.keys()
        or row.keys() - required - set(optional)
    ):
        raise ValueError(f"{name} requires {sorted(required)}. Optional fields: {list(optional)}.")


def label(pad: Pad) -> str:
    return f"{pad.refdes}.{pad.pin}"


class PadIndex:
    """Keep physical lands as obstacles, but never guess which duplicate is a port."""

    def __init__(self, board: BoardGeometry):
        self.board = board
        self.parts: dict[str, Component] = {}
        self.duplicates: set[str] = set()
        for part in board.components:
            if part.refdes in self.parts:
                self.duplicates.add(part.refdes)
            self.parts[part.refdes] = part
        self.raw_counts = Counter(label(p) for p in board.pads)
        self.lands = physical_lands(board)
        self.by_ref: dict[str, list[Pad]] = defaultdict(list)
        self.by_label: dict[str, Pad] = {}
        for p in self.lands:
            self.by_label[label(p)] = p
            self.by_ref[p.refdes].append(p)

    @cached_property
    def paired_nets(self) -> frozenset[str]:
        return paired_routing_nets(self.board)

    def part(self, ref: str) -> Component:
        if not isinstance(ref, str) or not ref.strip() or ref not in self.parts:
            raise ValueError(f"Unknown PCB component {ref!r}.")
        if ref in self.duplicates:
            raise ValueError(f"Ambiguous component {ref!r}. Provide a single-board export.")
        return self.parts[ref]

    def pad(self, name: str) -> Pad:
        if not isinstance(name, str) or not name.strip() or not self.raw_counts[name]:
            raise ValueError(f"Unknown pad {name!r}. Use the exact REF.PIN from the board.")
        if self.raw_counts[name] > 1:
            raise ValueError(f"Ambiguous pad {name!r}. Multiple records share this endpoint.")
        p = self.by_label.get(name)
        if not p or not p.pin or not p.refdes:
            raise ValueError(f"No resolved physical land for {name!r}.")
        if p.refdes in self.duplicates:
            raise ValueError(f"Ambiguous component for {name!r}.")
        return p

    def pairs(self, rows: list[dict]) -> list[tuple[Pad, Pad]]:
        result = []
        seen = set()
        for i, row in enumerate(items(rows, "pairs", MAX_PAIRS)):
            fields(row, f"pairs[{i}]", {"from_pad", "to_pad"})
            a, b = self.pad(row["from_pad"]), self.pad(row["to_pad"])
            key = (label(a), label(b))
            if a is b or key in seen:
                raise ValueError(f"Identical endpoints or repeated pair {key}.")
            seen.add(key)
            result.append((a, b))
        return result
