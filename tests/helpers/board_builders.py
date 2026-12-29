"""Shared synthetic PCB, stackup, component, and coupon builders for tests."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.pinout import PinRecord
from eprjphys.core.topology_parts import Part, _role
from eprjphys.core.units import mm_to_m, oz_to_m

TESTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TESTS_DIR.parent
FIXTURES_DIR = TESTS_DIR / "fixtures" / "public"
MINI_EPRJ3 = FIXTURES_DIR / "mini_4layer.eprj3"
DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"

TOP = "Top Layer"
BOTTOM = "Bottom Layer"


def rect(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    closed: bool = True,
) -> tuple[tuple[float, float], ...]:
    """Return an axis-aligned rectangle ring in mm."""
    pts = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return (*pts, (x0, y0)) if closed else pts


_rect = rect


def rotated_rect(
    cx: float,
    cy: float,
    w: float,
    h: float,
    angle_deg: float,
) -> tuple[tuple[float, float], ...]:
    """Return a closed rotated rectangle ring centered at (cx, cy)."""
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hw, hh = w / 2.0, h / 2.0
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh), (-hw, -hh)]
    return tuple((cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in corners)


def rectangle(x: float, y: float, w: float, h: float) -> tuple[tuple[float, float], ...]:
    """Return an open rectangular vertex tuple from origin (x, y) and size (w, h)."""
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def pair(a: str, b: str) -> dict[str, str]:
    """Build a pad-pair probe descriptor."""
    return {"from_pad": a, "to_pad": b}


PAIRS = [pair("J1.1", "U1.8")]


def _physics_two_layer_stackup(
    *,
    copper_oz: float = 1.0,
    core_mm: float = 1.5,
    top_name: str = "TopLayer",
    bottom_name: str = "BottomLayer",
    permittivity: float = 4.5,
) -> list[StackupLayer]:
    """Build a standard 2-layer FR4 copper/dielectric/copper stackup for physics tests."""
    return [
        StackupLayer(name=top_name, index=1, kind="copper", thickness_m=oz_to_m(copper_oz)),
        StackupLayer(
            name="FR4_1",
            index=2,
            kind="dielectric",
            thickness_m=mm_to_m(core_mm),
            material="FR4",
            permittivity=permittivity,
            thermal_k_xy_w_per_mk=0.8,
            thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(name=bottom_name, index=3, kind="copper", thickness_m=oz_to_m(copper_oz)),
    ]


def two_layer_stackup(
    *,
    dielectric_thickness_m: float = 1.5e-3,
    material: str | None = "FR4",
    include_layer_ids: bool = False,
) -> list[StackupLayer]:
    """Return a standard 2-layer FR4 stackup."""
    top_kw = {"layer_id": 1} if include_layer_ids else {}
    bot_kw = {"layer_id": 2} if include_layer_ids else {}
    core_kw = {"material": material} if material is not None else {}
    return [
        StackupLayer(name="Top Layer", index=0, kind="copper", thickness_m=35e-6, **top_kw),
        StackupLayer(
            name="Core",
            index=1,
            kind="dielectric",
            thickness_m=dielectric_thickness_m,
            **core_kw,
        ),
        StackupLayer(name="Bottom Layer", index=2, kind="copper", thickness_m=35e-6, **bot_kw),
    ]


def four_layer_stackup() -> list[StackupLayer]:
    """Return a standard 4-layer FR4 stackup with JLC-style layer IDs."""
    return [
        StackupLayer(name="Top Layer", index=0, kind="copper", thickness_m=35e-6, layer_id=1),
        StackupLayer(
            name="Prepreg1", index=1, kind="dielectric", thickness_m=0.2e-3, material="FR4"
        ),
        StackupLayer(name="Inner1", index=2, kind="copper", thickness_m=17.5e-6, layer_id=15),
        StackupLayer(name="Core", index=3, kind="dielectric", thickness_m=1.1e-3, material="FR4"),
        StackupLayer(name="Inner2", index=4, kind="copper", thickness_m=17.5e-6, layer_id=16),
        StackupLayer(
            name="Prepreg2", index=5, kind="dielectric", thickness_m=0.2e-3, material="FR4"
        ),
        StackupLayer(name="Bottom Layer", index=6, kind="copper", thickness_m=35e-6, layer_id=2),
    ]


def _board(
    name: str = "synthetic_board",
    *,
    stackup: list[StackupLayer] | None = None,
    nets: dict[str, NetInfo] | None = None,
    polygons: list[CopperPolygon] | None = None,
    traces: list[TraceSegment] | None = None,
    vias: list[Via] | None = None,
    pads: list[Pad] | None = None,
    components: list[Component] | None = None,
    outline: BoardOutline | None = None,
) -> BoardGeometry:
    """Convenience constructor for synthetic ``BoardGeometry`` test fixtures."""
    return BoardGeometry(
        name=name,
        stackup=stackup if stackup is not None else _physics_two_layer_stackup(),
        nets=nets or {},
        polygons=polygons or [],
        traces=traces or [],
        vias=vias or [],
        pads=pads or [],
        components=components or [],
        outline=outline,
    )


def make_board_with_ic_footprints() -> BoardGeometry:
    """Build a synthetic 2-layer board with recognizable JLC/KiCad power IC footprints."""
    outline = BoardOutline(exterior_mm=rect(0.0, 0.0, 40.0, 30.0))
    stackup = _physics_two_layer_stackup()
    polygons = [
        CopperPolygon(net="VDD_3V3", layer="TopLayer", exterior_mm=rect(2.0, 5.0, 38.0, 25.0)),
        CopperPolygon(net="GND", layer="BottomLayer", exterior_mm=rect(2.0, 2.0, 38.0, 28.0)),
    ]
    traces = [
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(6.0, 15.0),
            end_mm=(30.0, 15.0),
            width_mm=2.0,
        )
    ]
    components = [
        Component(
            refdes="U1",
            component_id="c_u1",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            footprint="QFN-24_L4.0-W4.0-P0.50-TL-EP",
            value="BUCK_3V3",
        ),
        Component(
            refdes="VR1",
            component_id="c_vr1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=15.0,
            footprint="SOT-223-3_L6.5-W3.4",
            value="AMS1117-3.3",
        ),
        Component(
            refdes="Q1",
            component_id="c_q1",
            layer="TopLayer",
            x_mm=30.0,
            y_mm=15.0,
            footprint="DFN-5x6-EP",
            value="NMOS",
        ),
        Component(
            refdes="R1",
            component_id="c_r1",
            layer="TopLayer",
            x_mm=35.0,
            y_mm=15.0,
            footprint="R0603",
            value="10k",
        ),
    ]
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            width_mm=2.5,
            height_mm=2.5,
        ),
        Pad(
            refdes="VR1",
            pin="2",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=15.0,
            width_mm=2.0,
            height_mm=2.0,
        ),
        Pad(
            refdes="Q1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=30.0,
            y_mm=15.0,
            width_mm=2.0,
            height_mm=2.0,
        ),
        Pad(
            refdes="R1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=35.0,
            y_mm=15.0,
            width_mm=0.8,
            height_mm=0.8,
        ),
        Pad(
            refdes="U1",
            pin="EP",
            net="GND",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            width_mm=2.6,
            height_mm=2.6,
        ),
    ]
    return BoardGeometry(
        name="Thermal2RSynthBoard",
        stackup=stackup,
        nets={
            "VDD_3V3": NetInfo(name="VDD_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        polygons=polygons,
        traces=traces,
        pads=pads,
        components=components,
        outline=outline,
    )


_make_board_with_ic_footprints = make_board_with_ic_footprints


def board_case() -> BoardGeometry:
    """Two-layer GND coupon with a single stitching via for field-study tests."""
    return BoardGeometry(
        name="barrel_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon("GND", layer, ((0, 0), (16, 0), (16, 8), (0, 8), (0, 0)))
            for layer in ("Top", "Bot")
        ],
        vias=[Via("GND", 3.5, 2.5, 0.3, 0.6, "Top", "Bot")],
    )


def coupon(double: bool = True) -> BoardGeometry:
    """Build a 3-copper-layer decoupling capacitor mounting fanout coupon."""
    outline = ((0, 0), (12, 0), (12, 8), (0, 8))
    board = BoardGeometry(
        "cap_fanout",
        stackup=[
            StackupLayer("S", 0, "copper", 35e-6),
            StackupLayer("D", 1, "dielectric", 0.15e-3, permittivity=4.1),
            StackupLayer("G", 2, "copper", 35e-6),
            StackupLayer("Core", 3, "dielectric", 0.8e-3, permittivity=4.1),
            StackupLayer("P", 4, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "VCC": NetInfo("VCC", is_power=True)},
        components=[Component("C1", "cap", "S", 5, 4, footprint="0402", value="100nF")],
        polygons=[CopperPolygon("GND", "G", outline), CopperPolygon("VCC", "P", outline)],
        pads=[
            Pad("C1", "1", "VCC", "S", 4, 4, 0.45, 0.45),
            Pad("C1", "2", "GND", "S", 6, 4, 0.45, 0.45),
            Pad("U1", "1", "VCC", "S", 10, 4, 0.45, 0.45),
        ],
    )
    for x, net, layer in [(4, "VCC", "P"), (6, "GND", "G")]:
        for y in [5, 3] if double else [5]:
            board.traces.append(TraceSegment(net, "S", (x, 4), (x, y), 0.2))
            board.vias.append(Via(net, x, y, 0.3, 0.6, "S", layer))
    return board


def strip() -> BoardGeometry:
    """Single-layer uniform copper strip with end pads J1.1 and U1.8."""
    return BoardGeometry(
        "uniform conductor",
        stackup=[StackupLayer(TOP, 0, "copper", 35e-6)],
        pads=[Pad("J1", "1", "PWR", TOP, 0.5, 1, 1, 2), Pad("U1", "8", "PWR", TOP, 9.5, 1, 1, 2)],
        polygons=[CopperPolygon("PWR", TOP, rectangle(0, 0, 10, 2))],
    )


def scene() -> BoardGeometry:
    """Two-layer pad-probe scene with traces, vias, pours, keepouts, and internal cutout."""
    board = BoardGeometry(
        "coupon",
        stackup=[
            StackupLayer(TOP, 0, "copper", 35e-6),
            StackupLayer("FR4", 1, "dielectric", 1.5e-3),
            StackupLayer(BOTTOM, 2, "copper", 35e-6),
        ],
        traces=[TraceSegment("VDD", TOP, (2, 2), (2, 6), 0.25)],
        vias=[Via("GND", 6, 2, 0.2, 0.5, TOP, BOTTOM)],
        polygons=[CopperPolygon("GND", BOTTOM, rectangle(1, 1, 6, 6))],
        pours=[PourRegion("empty", "GND", TOP, rectangle(0, 0, 8, 8))],
        keepouts=[KeepoutRegion(TOP, rectangle(5, 1, 2, 2), prohibit_types=("COMPONENT",))],
        outline=BoardOutline(rectangle(0, 0, 8, 8), (rectangle(3, 3, 2, 2),)),
    )
    for ref, x, y, net in [
        ("A1", 2, 2, "VDD"),
        ("B1", 6, 2, "GND"),
        ("C1", 2, 6, "VDD"),
        ("D1", 6, 6, ""),
        ("X1", 2, 2, "GND"),
    ]:
        layer = BOTTOM if ref == "X1" else TOP
        board.components.append(Component(ref, ref, layer, x, y))
        board.pads.append(Pad(ref, "1", net, layer, x, y, 0.6, 0.6))
    return board


KICAD_2LAYER = """
(kicad_pcb (version 20221018) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (36 "B.SilkS" user "B.Silkscreen")
    (44 "Edge.Cuts" user)
  )
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
  (net 1 "VCC_3V3")
  (net 2 "GND")
  (net 3 "/usb/USB_DP")
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu")
    (tstamp 1111-aaaa)
    (at 10 5 90)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd roundrect (at -1 0 90) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 1 "VCC_3V3"))
    (pad "2" smd roundrect (at 1 0 90) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 2 "GND"))
  )
  (segment (start 2 5) (end 9 5) (width 0.5) (layer "F.Cu") (net 1) (tstamp s1))
  (segment (start 2 8) (end 9 8) (width 0.2) (layer "F.SilkS") (net 1) (tstamp s2))
  (arc (start 12 10) (mid 14 12) (end 16 10) (width 0.25) (layer "B.Cu") (net 3))
  (via (at 5 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1) (tstamp v1))
  (zone (net 2) (net_name "GND") (layer "B.Cu") (tstamp z1) (name "GND_POUR")
    (priority 1)
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "B.Cu")
      (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )
  (zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (tstamp k1) (name "NO_ROUTE")
    (keepout (tracks not_allowed) (vias not_allowed) (pads allowed)
      (copperpour not_allowed) (footprints allowed))
    (polygon (pts (xy 20 10) (xy 25 10) (xy 25 15) (xy 20 15)))
  )
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
  (gr_text "label \\"quoted\\"" (at 1 1) (layer "F.SilkS"))
)
"""


def make_board(
    *,
    name: str = "unit_test_board",
    width: float = 40.0,
    height: float = 30.0,
    cutouts: tuple[tuple[tuple[float, float], ...], ...] = (),
    stackup: list[StackupLayer] | None = None,
    with_stackup: bool = True,
    closed_outline: bool = True,
    **kwargs: Any,
) -> BoardGeometry:
    """Build a BoardGeometry with a rectangular outline and default 2-layer stackup."""
    outline = kwargs.pop(
        "outline",
        BoardOutline(
            exterior_mm=rect(0.0, 0.0, width, height, closed=closed_outline),
            cutouts_mm=cutouts,
        ),
    )
    resolved_stackup = (
        stackup if stackup is not None else (two_layer_stackup() if with_stackup else [])
    )
    return BoardGeometry(
        name=name,
        stackup=resolved_stackup,
        outline=outline,
        **kwargs,
    )


def make_component_body(
    refdes: str,
    x_mm: float,
    y_mm: float,
    w_mm: float,
    h_mm: float,
    *,
    angle_deg: float = 0.0,
    layer: str = "Top Layer",
    graphic_layer: str | None = None,
    width_mm: float = 0.0,
    filled: bool = False,
) -> Component:
    """Build a Component carrying a rotated rectangular FootprintGraphic body."""
    path = rotated_rect(x_mm, y_mm, w_mm, h_mm, angle_deg)
    return Component(
        refdes=refdes,
        component_id=refdes.lower(),
        layer=layer,
        x_mm=x_mm,
        y_mm=y_mm,
        angle_deg=angle_deg,
        footprint_graphics=(
            FootprintGraphic(
                layer=graphic_layer or layer,
                paths_mm=(path,),
                width_mm=width_mm,
                filled=filled,
            ),
        ),
    )


def make_topology_pins(
    ref: str,
    count: int,
    names: tuple[str, ...] = (),
) -> tuple[PinRecord, ...]:
    """Build synthetic PinRecords for topology rule unit tests."""
    return tuple(
        PinRecord(
            ref,
            str(i + 1),
            net=f"N{i + 1}",
            pin_name=names[i] if i < len(names) else f"P{i + 1}",
        )
        for i in range(count)
    )


def make_topology_part(
    ref: str,
    pin_count: int,
    model: str = "",
    footprint: str = "",
    *,
    symbol: str = "",
    value: str = "",
    pin_names: tuple[str, ...] = (),
    device: dict[str, str] | None = None,
) -> Part:
    """Build a synthetic topology Part with role inferred from its metadata."""
    pins = make_topology_pins(ref, pin_count, pin_names)
    desc = f"{symbol} {value} {model} {footprint}".upper()
    kind = _role(ref, pins, desc)
    return Part(
        ref=ref,
        kind=kind,
        pins=pins,
        symbol=symbol or model,
        value=value or model,
        footprint=footprint,
        placement=None,
        model=model,
        device=device or {},
    )
