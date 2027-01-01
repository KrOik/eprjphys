"""Schematic layout and 3D mesh snapshots shared by adapters and gate solvers.

Schematic geometry keeps the native JLC EDA sheet unit (10 mil = 0.254 mm per
unit) so ERC/lint thresholds port 1:1 from the reference scripts; use
:func:`sheet_to_mm` when millimetres are needed. Sheet coordinates are stored
exactly as the EDA writes them (no Y flip). 3D data is in board millimetres,
right-handed, Y-up, Z-up from the board bottom as exported by the EDA client.

These types live in ``core`` so ``solvers`` never import ``adapters``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

SHEET_UNIT_MM: float = 0.254

BBox = tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y)
Point2D = tuple[float, float]


def sheet_to_mm(value: float) -> float:
    """Convert a 10-mil sheet coordinate/length to millimetres."""
    return float(value) * SHEET_UNIT_MM


@dataclass(frozen=True, slots=True)
class SheetPinTip:
    refdes: str
    pin_number: str
    x_sheet: float
    y_sheet: float
    pin_name: str = ""
    electrical_type: str = "unspecified"
    no_connect: bool = False
    net: str = ""
    page_name: str = ""


@dataclass(frozen=True, slots=True)
class SheetSymbolBox:
    refdes: str
    page_name: str
    origin_x: float
    origin_y: float
    bbox_sheet: BBox
    rotation_deg: float = 0.0
    is_power_flag: bool = False
    is_net_port: bool = False
    device_title: str = ""
    value: str = ""
    part_unit: str = ""


@dataclass(frozen=True, slots=True)
class SheetWireSegment:
    page_name: str
    start: Point2D
    end: Point2D
    net: str = ""
    wire_id: str = ""


@dataclass(frozen=True, slots=True)
class SheetLabelBox:
    """Net label / net port / power flag text box."""

    page_name: str
    text: str
    x_sheet: float
    y_sheet: float
    bbox_sheet: BBox
    kind: str = "label"  # "label" | "port" | "power"
    net: str = ""


@dataclass(frozen=True, slots=True)
class SheetTextBox:
    page_name: str
    text: str
    bbox_sheet: BBox


@dataclass(frozen=True, slots=True)
class SheetFrameBox:
    """Drawing frame or functional block rectangle."""

    page_name: str
    bbox_sheet: BBox
    kind: str = "frame"  # "frame" | "block"
    title: str = ""


@dataclass(slots=True)
class SchematicLayoutSnapshot:
    """Per-page schematic geometry plus pin-level connectivity."""

    name: str = ""
    pages: list[str] = field(default_factory=list)
    symbols: list[SheetSymbolBox] = field(default_factory=list)
    pins: list[SheetPinTip] = field(default_factory=list)
    wires: list[SheetWireSegment] = field(default_factory=list)
    labels: list[SheetLabelBox] = field(default_factory=list)
    texts: list[SheetTextBox] = field(default_factory=list)
    frames: list[SheetFrameBox] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    # Alternate label -> canonical label, sourced only from explicit short symbols.
    net_aliases: dict[str, str] = field(default_factory=dict)

    def pins_by_net(self) -> dict[str, list[SheetPinTip]]:
        out: dict[str, list[SheetPinTip]] = {}
        for pin in self.pins:
            if pin.net:
                out.setdefault(pin.net, []).append(pin)
        return {net: out[net] for net in sorted(out)}

    def netlist(self) -> dict[str, dict[str, str]]:
        """``{refdes: {pin_number: net}}`` for connected pins (sorted, deterministic)."""
        out: dict[str, dict[str, str]] = {}
        for pin in sorted(self.pins, key=lambda p: (p.refdes, p.pin_number)):
            if pin.net:
                out.setdefault(pin.refdes, {})[pin.pin_number] = pin.net
        return out


@dataclass(slots=True, eq=False)
class Mesh3DSnapshot:
    """Triangle soup in board mm: ``vertices`` (N, 3) float64, ``faces`` (M, 3) int64."""

    vertices: np.ndarray
    faces: np.ndarray
    source: str = ""
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        verts = np.asarray(self.vertices, dtype=np.float64).reshape(-1, 3)
        faces = np.asarray(self.faces, dtype=np.int64).reshape(-1, 3)
        if faces.size and (faces.min() < 0 or faces.max() >= len(verts)):
            raise ValueError("Mesh3DSnapshot face index out of range")
        self.vertices = verts
        self.faces = faces

    @property
    def vertex_count(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def face_count(self) -> int:
        return int(self.faces.shape[0])


@dataclass(frozen=True, slots=True)
class Component3DAnchor:
    """Placed footprint as seen by the 3D export (board mm, Y-up).

    ``layer`` is the placement side: ``"top"`` or ``"bottom"``.
    ``pad_boxes_mm`` holds absolute pad AABBs ``(min_x, min_y, max_x, max_y)``.
    ``model_uuid`` empty means no 3D model is bound; ``exported`` False means a
    model is bound but no solid came out of the export.
    """

    refdes: str
    layer: str
    x_mm: float
    y_mm: float
    angle_deg: float = 0.0
    pad_boxes_mm: tuple[BBox, ...] = ()
    model_uuid: str = ""
    model_title: str = ""
    exported: bool = True
    attributes: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def has_model(self) -> bool:
        return bool(self.model_uuid)


__all__ = [
    "SHEET_UNIT_MM",
    "Component3DAnchor",
    "Mesh3DSnapshot",
    "SchematicLayoutSnapshot",
    "SheetFrameBox",
    "SheetLabelBox",
    "SheetPinTip",
    "SheetSymbolBox",
    "SheetTextBox",
    "SheetWireSegment",
    "sheet_to_mm",
]
