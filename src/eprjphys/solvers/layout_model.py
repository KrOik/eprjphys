"""Shared board evidence, thresholds and measurements for layout screening."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

import shapely as sh

from eprjphys.core.intent import PowerIntent
from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.power_components import (
    ground_nets,
    identify_converter,
    nets,
    normalized,
    physical_parts,
    text,
)
from eprjphys.core.topology_parts import fuse_parts

from .layout_copper import CopperAtlas, layout_pads
from .stitch_coverage import pad_shape

ICS = {"transceiver_ic", "mcu_soc", "power_converter", "power_switch"}


def pad_key(p):
    return p.refdes, p.pin, p.layer, p.x_mm, p.y_mm, p.net


def description(part):
    return " ".join(
        [
            text(part),
            part.footprint.upper(),
            part.placement.part_class.upper() if part.placement else "",
        ]
    )


@dataclass(frozen=True, slots=True)
class LayoutIssue:
    rule_code: str
    net: str
    layer: str
    x_mm: float
    y_mm: float
    measured: float
    refdes: str
    pin: str
    evidence: dict


@dataclass
class LayoutAudit:
    findings: list[LayoutIssue] = field(default_factory=list)
    checked: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)
    loops: list[dict] = field(default_factory=list)

    def record(self, code, measured, *, pad=None, net=None, layer=None, loc=None, **data):
        limit = LAYOUT_LIMITS[code]
        if not math.isfinite(measured):
            raise ValueError("Layout measurements must be finite")
        if hasattr(self, "_measurements"):
            self._measurements.append(
                (code, measured, dict(pad=pad, net=net, layer=layer, loc=loc, **data))
            )
        self.checked[code] += 1
        if not limit.tripped(measured):
            return
        if pad:
            loc = loc or (pad.x_mm, pad.y_mm)
            layer = layer or pad.layer
            net = net or pad.net
        self.findings.append(
            LayoutIssue(
                code,
                net,
                layer,
                round(loc[0], 6),
                round(loc[1], 6),
                round(measured, 7),
                pad.refdes if pad else "",
                pad.pin if pad else "",
                data,
            )
        )


def footprint_hull(place, shapes):
    """Approximate occupied area in board coordinates, not a certified courtyard."""
    outlines = list(shapes)
    if place:
        # JLC graphics already include rotation and mirroring. Ignore the opposite face.
        for graphic in place.footprint_graphics:
            if graphic.layer != place.layer:
                continue
            for path in graphic.paths_mm:
                if len(path) < 2:
                    continue
                line = sh.LineString(path)
                outlines.append(line.buffer(graphic.width_mm / 2) if graphic.width_mm > 0 else line)
    return sh.GeometryCollection(outlines).convex_hull


class LayoutContext:
    def __init__(self, board, intent=None):
        self.board = board
        self.audit = LayoutAudit()
        self.intent = intent or PowerIntent()
        self.pads = sorted(layout_pads(board), key=pad_key)
        self.copper = CopperAtlas(board, self.pads)
        # Use the same physical terminals as the power draft, not schematic-only
        # components. DNP pads remain real copper but never act as fitted parts.
        pin_board = replace(board, pads=self.pads)
        self.parts = physical_parts(pin_board, fuse_parts(ProjectPinNetlist("", "pcb"), pin_board))
        self.grounds = (
            ground_nets(self.parts, pin_board)
            | set(self.intent.ground_nets)
            | {n for n in self.copper.nets if is_ground_like_net(n)}
        )
        self.rails = {n for n in self.copper.nets if is_power_or_supply_net(n)}
        self.rails.update(n for n, info in board.nets.items() if info.is_power)
        self.rails.update(r.net for r in self.intent.rails)
        self.pad_map = defaultdict(list)
        self.attached = defaultdict(list)
        self.pin = {}
        for p in self.pads:
            if p.refdes in self.parts:
                self.pad_map[p.refdes].append(p)
        for ref, part in self.parts.items():
            for pin in part.pins:
                self.pin[ref, pin.pin_number] = pin
            for n in sorted(nets(part)):
                self.attached[n].append(part)
        self.stages = {}
        for part in self.parts.values():
            stage = identify_converter(part, self.attached, self.grounds)
            if stage:
                self.stages[part.ref] = stage
                self.rails.update((stage.src, stage.dst))
        self.switch = {s.switch for s in self.stages.values() if s.switch}
        self.rails.difference_update(self.grounds | self.switch)

    def pads_for(self, ref, net=None):
        return [p for p in self.pad_map[ref] if net is None or p.net == net]

    def function(self, pad):
        pin = self.pin.get((pad.refdes, pad.pin))
        return normalized(pin) if pin else ""

    def grounds_for(self, ref, domain=None, *, terminals=False):
        # Strapped inputs on a ground net are not IC return terminals. Retain
        # the net-based fallback only if there is no explicit ground function.
        pads = [
            p
            for p in self.pad_map[ref]
            if p.net in self.grounds and (not domain or p.net == domain)
        ]
        if not terminals or self.parts[ref].kind not in ICS:
            return pads
        return [
            p for p in pads if re.fullmatch(r"(?:[APSD]?GND|[APD]?VSS)[ADP]?\d*", self.function(p))
        ] or pads

    def hull(self, ref):
        return footprint_hull(self.parts[ref].placement, map(pad_shape, self.pad_map[ref]))

    def layer(self, ref):
        place = self.parts[ref].placement
        if place and place.layer in self.copper.z:
            return place.layer
        return next(
            (p.layer for p in self.pad_map[ref] if p.layer in self.copper.z),
            self.copper.layers[0] if self.copper.layers else "",
        )
