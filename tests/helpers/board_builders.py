"""Reusable board, polygon, stackup, and component builders for tests."""

from __future__ import annotations

import math
from typing import Any

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    FootprintGraphic,
    StackupLayer,
)
from eprjphys.core.pinout import PinRecord
from eprjphys.core.topology_parts import Part, _role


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
