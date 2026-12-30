"""Deterministically generate the original Apache-2.0 EprjPhys two-layer reference PCB.

Outputs ``src/eprjphys/demo/eprjphys_demo.epro2``, a synthetic, original two-layer
embedded controller reference board authored specifically for EprjPhys under the
Apache-2.0 license. It contains zero third-party footprints, silkscreen artwork,
or layout geometry.

Features:
- 64 mm x 40 mm two-layer FR4 board (1 oz Top/Bottom copper, 1.6 mm FR4 core)
- Two power rails (``+5V`` and ``3V3``) plus ``GND`` reference pours
- ``USB1`` (USB-C input) -> ``LDO1`` (3.3 V regulator) -> ``U1`` (32-pin reference MCU)
- Representative decoupling capacitors (X5R/X7R/C0G), crystal, resistors, LED, headers
- Intentional narrow power-trace bottlenecks and via transitions that produce clear
  coupled electrothermal hotspots and measurable IR drop on both ``+5V`` and ``3V3``
- ``USB_DP`` / ``USB_DM`` differential pair, ``SWCLK`` / ``SWDIO`` debug lines,
  and ``SPI_CLK`` / ``SPI_MOSI`` / ``UART_TX`` expansion traces

Usage:
    python scripts/build_demo_board.py          # regenerate eprjphys_demo.epro2
    python scripts/build_demo_board.py --check  # verify existing archive is current
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"

MM_TO_MIL = 1.0 / 0.0254
MM_TO_POURED_10MIL = MM_TO_MIL / 10.0

# Deterministic ZIP timestamp: 2026-01-01 00:00:00
_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)


def _mil(mm: float) -> float:
    return round(mm * MM_TO_MIL, 3)


def _p10(mm: float) -> float:
    return round(mm * MM_TO_POURED_10MIL, 3)


def _rect_path_mil(x0: float, y0: float, x1: float, y1: float) -> list[list[Any]]:
    a, b, c, d = _mil(x0), _mil(y0), _mil(x1), _mil(y1)
    return [[a, b, "L", c, b, c, d, a, d, a, b]]


def _rect_path_p10(x0: float, y0: float, x1: float, y1: float) -> list[list[Any]]:
    a, b, c, d = _p10(x0), _p10(y0), _p10(x1), _p10(y1)
    return [[a, b, "L", c, b, c, d, a, d, a, b]]


class _EpruBuilder:
    def __init__(self) -> None:
        self._lines: list[str] = []
        self._ticket = 1

    def rec(self, rec_type: str, payload: dict[str, Any], rec_id: str | None = None) -> None:
        head: dict[str, Any] = {"type": rec_type, "ticket": self._ticket}
        if rec_id is not None:
            head["id"] = rec_id
        self._ticket += 1
        head_s = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
        pay_s = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._lines.append(f"{head_s}||{pay_s}|")

    def dochead(self, doc_type: str, uuid: str, **extra: Any) -> None:
        payload: dict[str, Any] = {"docType": doc_type, "uuid": uuid}
        payload.update(extra)
        self.rec("DOCHEAD", payload)

    def pad_smd(
        self,
        pad_id: str,
        num: str,
        cx_mm: float,
        cy_mm: float,
        w_mm: float,
        h_mm: float,
        layer_id: int = 1,
    ) -> None:
        self.rec(
            "PAD",
            {
                "layerId": layer_id,
                "num": num,
                "centerX": _mil(cx_mm),
                "centerY": _mil(cy_mm),
                "defaultPad": {
                    "padType": "RECT",
                    "width": _mil(w_mm),
                    "height": _mil(h_mm),
                },
                "hole": None,
                "plated": True,
            },
            rec_id=pad_id,
        )

    def pad_th(
        self,
        pad_id: str,
        num: str,
        cx_mm: float,
        cy_mm: float,
        dia_mm: float,
        hole_mm: float,
    ) -> None:
        self.rec(
            "PAD",
            {
                "layerId": 12,  # Multi-layer
                "num": num,
                "centerX": _mil(cx_mm),
                "centerY": _mil(cy_mm),
                "defaultPad": {
                    "padType": "ELLIPSE",
                    "width": _mil(dia_mm),
                    "height": _mil(dia_mm),
                },
                "hole": {
                    "holeType": "ROUND",
                    "diameter": _mil(hole_mm),
                },
                "plated": True,
            },
            rec_id=pad_id,
        )

    def trace(
        self,
        tid: str,
        net: str,
        layer_id: int,
        x0_mm: float,
        y0_mm: float,
        x1_mm: float,
        y1_mm: float,
        width_mm: float,
    ) -> None:
        self.rec(
            "LINE",
            {
                "netName": net,
                "layerId": layer_id,
                "startX": _mil(x0_mm),
                "startY": _mil(y0_mm),
                "endX": _mil(x1_mm),
                "endY": _mil(y1_mm),
                "width": _mil(width_mm),
            },
            rec_id=tid,
        )

    def polyline(
        self,
        prefix: str,
        net: str,
        layer_id: int,
        pts: list[tuple[float, float]],
        width_mm: float,
    ) -> None:
        for idx in range(len(pts) - 1):
            x0, y0 = pts[idx]
            x1, y1 = pts[idx + 1]
            self.trace(f"{prefix}_{idx}", net, layer_id, x0, y0, x1, y1, width_mm)

    def via(
        self,
        vid: str,
        net: str,
        x_mm: float,
        y_mm: float,
        hole_mm: float = 0.30,
        dia_mm: float = 0.60,
    ) -> None:
        self.rec(
            "VIA",
            {
                "netName": net,
                "centerX": _mil(x_mm),
                "centerY": _mil(y_mm),
                "holeDiameter": _mil(hole_mm),
                "viaDiameter": _mil(dia_mm),
                "viaType": "NORMAL",
            },
            rec_id=vid,
        )

    def pour(
        self,
        pid: str,
        net: str,
        layer_id: int,
        name: str,
        order: int,
        outline_rect: tuple[float, float, float, float],
        fill_rects: list[tuple[float, float, float, float]],
    ) -> None:
        self.rec(
            "POUR",
            {
                "netName": net,
                "layerId": layer_id,
                "name": name,
                "order": order,
                "path": _rect_path_mil(*outline_rect),
            },
            rec_id=pid,
        )
        self.rec(
            "POURED",
            {
                "pourFill": [
                    {"strokeWidth": 0, "fill": True, "path": _rect_path_p10(*r)}
                    for r in fill_rects
                ]
            },
            rec_id=json.dumps(["POURED", pid], separators=(",", ":")),
        )

    def component(
        self,
        cid: str,
        refdes: str,
        footprint: str,
        x_mm: float,
        y_mm: float,
        *,
        value: str,
        angle: float = 0.0,
        layer_id: int = 1,
        package: str | None = None,
        pin_nets: dict[str, str] | None = None,
        pad_id_map: dict[str, str] | None = None,
        extra_attrs: dict[str, str] | None = None,
    ) -> None:
        self.rec(
            "COMPONENT",
            {
                "layerId": layer_id,
                "x": _mil(x_mm),
                "y": _mil(y_mm),
                "angle": angle,
            },
            rec_id=cid,
        )
        attrs: list[tuple[str, str]] = [
            ("Designator", refdes),
            ("Footprint", footprint),
            ("Value", value),
            ("Name", value),
        ]
        if package:
            attrs.append(("Package", package))
        if extra_attrs:
            attrs.extend(extra_attrs.items())
        for idx, (k, v) in enumerate(attrs):
            self.rec(
                "ATTR",
                {"parentId": cid, "key": k, "value": v},
                rec_id=f"attr_{cid}_{idx}",
            )
        if pin_nets:
            for pin_num, net_name in pin_nets.items():
                pad_eid = pad_id_map[pin_num] if pad_id_map else f"p{pin_num}"
                self.rec(
                    "PAD_NET",
                    {"padNet": net_name},
                    rec_id=json.dumps(["PAD_NET", cid, pin_num, pad_eid], separators=(",", ":")),
                )

    def text(self) -> str:
        return "\n".join(self._lines) + "\n"


def _add_footprints(b: _EpruBuilder) -> dict[str, dict[str, tuple[float, float]]]:
    """Define original synthetic footprints and return local pad coordinates (mm)."""
    coords: dict[str, dict[str, tuple[float, float]]] = {}

    # 1. USB-C 6-pin power/data edge connector (original synthetic layout)
    b.dochead("FOOTPRINT", "fp_usbc_ref")
    usbc_pads = {
        "1": (2.5, 4.0, 1.8, 0.9),   # +5V
        "2": (2.5, 2.4, 1.8, 0.9),   # GND
        "3": (2.5, 0.8, 1.6, 0.6),   # USB_DP
        "4": (2.5, -0.8, 1.6, 0.6),  # USB_DM
        "5": (2.5, -2.4, 1.6, 0.6),  # CC1
        "6": (2.5, -4.0, 1.6, 0.6),  # CC2
        "7": (-1.5, 4.6, 2.0, 1.4),  # Shield GND
        "8": (-1.5, -4.6, 2.0, 1.4), # Shield GND
    }
    coords["fp_usbc_ref"] = {}
    for num, (px, py, pw, ph) in usbc_pads.items():
        b.pad_smd(f"p{num}", num, px, py, pw, ph)
        coords["fp_usbc_ref"][num] = (px, py)

    # 2. SOT-223-4 linear regulator (original synthetic layout)
    b.dochead("FOOTPRINT", "fp_ldo_sot223")
    ldo_pads = {
        "1": (-2.3, -2.6, 1.1, 1.8),  # VIN (+5V)
        "2": (0.0, -2.6, 1.1, 1.8),   # GND
        "3": (2.3, -2.6, 1.1, 1.8),   # VOUT (3V3)
        "4": (0.0, 2.6, 3.4, 1.9),    # TAB (3V3)
    }
    coords["fp_ldo_sot223"] = {}
    for num, (px, py, pw, ph) in ldo_pads.items():
        b.pad_smd(f"p{num}", num, px, py, pw, ph)
        coords["fp_ldo_sot223"][num] = (px, py)

    # 3. 32-pin QFP-32 reference MCU (8 pins per side, 0.8 mm pitch, 7x7 mm body)
    b.dochead("FOOTPRINT", "fp_mcu_qfp32")
    coords["fp_mcu_qfp32"] = {}
    pitch = 0.8
    span = 4.6
    # Pins 1..8: left edge (top to bottom)
    for i in range(8):
        num = str(i + 1)
        px, py = -span, (3.5 - i) * pitch
        b.pad_smd(f"p{num}", num, px, py, 1.4, 0.45)
        coords["fp_mcu_qfp32"][num] = (px, py)
    # Pins 9..16: bottom edge (left to right)
    for i in range(8):
        num = str(9 + i)
        px, py = (-3.5 + i) * pitch, -span
        b.pad_smd(f"p{num}", num, px, py, 0.45, 1.4)
        coords["fp_mcu_qfp32"][num] = (px, py)
    # Pins 17..24: right edge (bottom to top)
    for i in range(8):
        num = str(17 + i)
        px, py = span, (-3.5 + i) * pitch
        b.pad_smd(f"p{num}", num, px, py, 1.4, 0.45)
        coords["fp_mcu_qfp32"][num] = (px, py)
    # Pins 25..32: top edge (right to left)
    for i in range(8):
        num = str(25 + i)
        px, py = (3.5 - i) * pitch, span
        b.pad_smd(f"p{num}", num, px, py, 0.45, 1.4)
        coords["fp_mcu_qfp32"][num] = (px, py)

    # 4. 0603 SMD 2-pin passive
    b.dochead("FOOTPRINT", "fp_smd_0603")
    b.pad_smd("p1", "1", -0.8, 0.0, 0.9, 1.0)
    b.pad_smd("p2", "2", 0.8, 0.0, 0.9, 1.0)
    coords["fp_smd_0603"] = {"1": (-0.8, 0.0), "2": (0.8, 0.0)}

    # 5. 0805 SMD 2-pin passive
    b.dochead("FOOTPRINT", "fp_smd_0805")
    b.pad_smd("p1", "1", -1.0, 0.0, 1.1, 1.3)
    b.pad_smd("p2", "2", 1.0, 0.0, 1.1, 1.3)
    coords["fp_smd_0805"] = {"1": (-1.0, 0.0), "2": (1.0, 0.0)}

    # 6. 2-pin crystal (3.2x2.5 mm)
    b.dochead("FOOTPRINT", "fp_xtal_2p")
    b.pad_smd("p1", "1", -1.3, 0.0, 1.2, 1.6)
    b.pad_smd("p2", "2", 1.3, 0.0, 1.2, 1.6)
    coords["fp_xtal_2p"] = {"1": (-1.3, 0.0), "2": (1.3, 0.0)}

    # 7. 1x6 through-hole header (2.54 mm pitch, horizontal)
    b.dochead("FOOTPRINT", "fp_hdr_1x6")
    coords["fp_hdr_1x6"] = {}
    for i in range(6):
        num = str(i + 1)
        px, py = (i - 2.5) * 2.54, 0.0
        b.pad_th(f"p{num}", num, px, py, 1.7, 1.0)
        coords["fp_hdr_1x6"][num] = (px, py)

    # 8. 1x4 through-hole header (2.54 mm pitch, vertical)
    b.dochead("FOOTPRINT", "fp_hdr_1x4")
    coords["fp_hdr_1x4"] = {}
    for i in range(4):
        num = str(i + 1)
        px, py = 0.0, (1.5 - i) * 2.54
        b.pad_th(f"p{num}", num, px, py, 1.7, 1.0)
        coords["fp_hdr_1x4"][num] = (px, py)

    # 9. M3 mounting hole
    b.dochead("FOOTPRINT", "fp_mh_m3")
    b.pad_th("p1", "1", 0.0, 0.0, 4.6, 3.2)
    coords["fp_mh_m3"] = {"1": (0.0, 0.0)}

    return coords


def build_epru_text() -> str:
    """Build the deterministic .epru stream for the Apache-2.0 2-layer reference board."""
    b = _EpruBuilder()
    fp_coords = _add_footprints(b)

    # PCB document header & metadata
    b.dochead("PCB", "pcb_eprjphys_demo", editVersion="4.1.126")
    b.rec("META", {"title": "eprjphys_reference_2layer", "board": "eprjphys_ref_2l_v1"}, rec_id="META")

    # 2-layer copper + 1.6 mm FR4 stackup
    b.rec(
        "LAYER",
        {"layerId": 1, "layerType": "TOP", "layerName": "Top Layer", "use": True},
        rec_id='["LAYER",1]',
    )
    b.rec(
        "LAYER",
        {"layerId": 2, "layerType": "BOTTOM", "layerName": "Bottom Layer", "use": True},
        rec_id='["LAYER",2]',
    )
    b.rec(
        "LAYER_PHYS",
        {"thickness": 1.378, "material": "Copper", "zIndex": 1000},
        rec_id='["LAYER_PHYS",1]',
    )
    b.rec(
        "LAYER_PHYS",
        {"thickness": 62.992, "material": "FR4", "permittivity": 4.5, "zIndex": 1001},
        rec_id='["LAYER_PHYS",361]',
    )
    b.rec(
        "LAYER_PHYS",
        {"thickness": 1.378, "material": "Copper", "zIndex": 1002},
        rec_id='["LAYER_PHYS",2]',
    )

    # Board outline: 64 mm x 40 mm
    w_mm, h_mm = 64.0, 40.0
    b.rec(
        "POLY",
        {
            "layerId": 11,
            "width": 10,
            "polyType": "BOARD_OUTLINE",
            "path": ["R", 0, _mil(h_mm), _mil(w_mm), _mil(h_mm), 0, 0],
        },
        rec_id="board_outline",
    )

    # Helper to compute absolute pad position (no rotation)
    def pad_pos(cx: float, cy: float, fp: str, pin: str) -> tuple[float, float]:
        dx, dy = fp_coords[fp][pin]
        return (round(cx + dx, 3), round(cy + dy, 3))

    # --- Components ---
    # USB1: USB-C power/data input at left edge
    usb_x, usb_y = 5.5, 20.0
    b.component(
        "c_usb1",
        "USB1",
        "fp_usbc_ref",
        usb_x,
        usb_y,
        value="USB-C-6P",
        package="USB-C-SMD",
        pin_nets={
            "1": "+5V",
            "2": "GND",
            "3": "USB_DP",
            "4": "USB_DM",
            "5": "USB_CC1",
            "6": "USB_CC2",
            "7": "GND",
            "8": "GND",
        },
    )

    # LDO1: +5V -> 3V3 linear voltage regulator
    ldo_x, ldo_y = 19.0, 27.5
    b.component(
        "c_ldo1",
        "LDO1",
        "fp_ldo_sot223",
        ldo_x,
        ldo_y,
        value="AMS1117-3.3",
        package="SOT-223",
        pin_nets={
            "1": "+5V",
            "2": "GND",
            "3": "3V3",
            "4": "3V3",
        },
    )

    # U1: 32-pin reference MCU
    u1_x, u1_y = 38.0, 20.0
    u1_pins = {
        "1": "3V3",
        "2": "GND",
        "3": "GPIO0",
        "4": "GPIO1",
        "5": "NRST",
        "6": "XTAL_IN",
        "7": "XTAL_OUT",
        "8": "GPIO2",
        "9": "GPIO3",
        "10": "USB_DP",
        "11": "USB_DM",
        "12": "LED_DRV",
        "13": "GPIO4",
        "14": "GPIO5",
        "15": "GND",
        "16": "3V3",
        "17": "GPIO6",
        "18": "GPIO7",
        "19": "SWCLK",
        "20": "SWDIO",
        "21": "GPIO8",
        "22": "GPIO9",
        "23": "GND",
        "24": "3V3",
        "25": "SPI_CLK",
        "26": "SPI_MOSI",
        "27": "UART_TX",
        "28": "UART_RX",
        "29": "GPIO10",
        "30": "GPIO11",
        "31": "GND",
        "32": "3V3",
    }
    b.component(
        "c_u1",
        "U1",
        "fp_mcu_qfp32",
        u1_x,
        u1_y,
        value="EPRJ-REF-MCU32",
        package="LQFP-32",
        pin_nets=u1_pins,
    )

    # Input decoupling capacitors on +5V
    caps_5v = [
        ("c_c1", "C1", "fp_smd_0805", 12.0, 25.5, "10uF 16V X5R", "0805"),
        ("c_c2", "C2", "fp_smd_0603", 15.0, 24.5, "100nF 16V X7R", "0603"),
    ]
    for cid, ref, fp, cx, cy, val, pkg in caps_5v:
        b.component(cid, ref, fp, cx, cy, value=val, package=pkg, pin_nets={"1": "+5V", "2": "GND"})

    # Output and MCU decoupling capacitors on 3V3
    caps_3v3 = [
        ("c_c3", "C3", "fp_smd_0805", 24.5, 25.5, "10uF 10V X5R", "0805"),
        ("c_c4", "C4", "fp_smd_0603", 31.0, 25.0, "100nF 16V X7R", "0603"),
        ("c_c5", "C5", "fp_smd_0603", 31.0, 21.5, "1uF 10V X5R", "0603"),
        ("c_c6", "C6", "fp_smd_0603", 39.5, 12.5, "100nF 16V X7R", "0603"),
        ("c_c7", "C7", "fp_smd_0603", 45.5, 22.5, "100nF 16V X7R", "0603"),
        ("c_c8", "C8", "fp_smd_0603", 36.5, 27.5, "100nF 16V X7R", "0603"),
        ("c_c9", "C9", "fp_smd_0603", 44.5, 27.5, "1uF 10V X5R", "0603"),
    ]
    for cid, ref, fp, cx, cy, val, pkg in caps_3v3:
        b.component(cid, ref, fp, cx, cy, value=val, package=pkg, pin_nets={"1": "3V3", "2": "GND"})

    # Crystal Y1 and load caps C10, C11 (C0G)
    b.component(
        "c_y1", "Y1", "fp_xtal_2p", 28.0, 17.0, value="8MHz", package="SMD-3225",
        pin_nets={"1": "XTAL_IN", "2": "XTAL_OUT"},
    )
    b.component(
        "c_c10", "C10", "fp_smd_0603", 25.5, 14.0, value="22pF 50V C0G", package="0603",
        pin_nets={"1": "XTAL_IN", "2": "GND"},
    )
    b.component(
        "c_c11", "C11", "fp_smd_0603", 30.5, 14.0, value="22pF 50V C0G", package="0603",
        pin_nets={"1": "XTAL_OUT", "2": "GND"},
    )

    # Resistors and status LED
    b.component(
        "c_r1", "R1", "fp_smd_0603", 28.5, 21.0, value="10k", package="0603",
        pin_nets={"1": "3V3", "2": "NRST"},
    )
    b.component(
        "c_r2", "R2", "fp_smd_0603", 37.0, 9.0, value="1k", package="0603",
        pin_nets={"1": "LED_DRV", "2": "LED_A"},
    )
    b.component(
        "c_led1", "LED1", "fp_smd_0603", 41.5, 9.0, value="GREEN-LED", package="0603",
        pin_nets={"1": "LED_A", "2": "GND"},
    )
    b.component(
        "c_r3", "R3", "fp_smd_0603", 12.5, 15.5, value="5.1k", package="0603",
        pin_nets={"1": "USB_CC1", "2": "GND"},
    )
    b.component(
        "c_r4", "R4", "fp_smd_0603", 12.5, 13.0, value="5.1k", package="0603",
        pin_nets={"1": "USB_CC2", "2": "GND"},
    )
    b.component(
        "c_r5", "R5", "fp_smd_0603", 18.0, 19.5, value="22R", package="0603",
        pin_nets={"1": "USB_DP", "2": "USB_DP"},
    )
    b.component(
        "c_r6", "R6", "fp_smd_0603", 18.0, 17.5, value="22R", package="0603",
        pin_nets={"1": "USB_DM", "2": "USB_DM"},
    )

    # Headers J1 (top expansion) and J2 (right debug)
    j1_x, j1_y = 42.0, 35.5
    b.component(
        "c_j1", "J1", "fp_hdr_1x6", j1_x, j1_y, value="HDR-1x6", package="HDR-TH-2.54-1x6",
        pin_nets={"1": "+5V", "2": "3V3", "3": "GND", "4": "SPI_CLK", "5": "SPI_MOSI", "6": "UART_TX"},
    )
    j2_x, j2_y = 57.5, 20.0
    b.component(
        "c_j2", "J2", "fp_hdr_1x4", j2_x, j2_y, value="SWD-1x4", package="HDR-TH-2.54-1x4",
        pin_nets={"1": "3V3", "2": "GND", "3": "SWCLK", "4": "SWDIO"},
    )

    # 4 corner mounting holes
    for idx, (mx, my) in enumerate([(3.5, 3.5), (60.5, 3.5), (60.5, 36.5), (3.5, 36.5)], start=1):
        b.component(
            f"c_mh{idx}", f"MH{idx}", "fp_mh_m3", mx, my, value="M3-HOLE", package="MH-3.2MM",
            pin_nets={"1": "GND"},
        )

    # --- Copper Pours ---
    # 1. Bottom Layer GND copper pour (main reference plane with a clean slot at x=49..51, y=12..25)
    b.pour(
        "pour_bot_gnd",
        "GND",
        2,
        "BOT_GND",
        0,
        (1.5, 1.5, 62.5, 38.5),
        [
            (1.5, 1.5, 48.5, 38.5),   # Left/center main ground plane
            (51.5, 1.5, 62.5, 38.5),  # Right ground island
            (48.5, 1.5, 51.5, 11.5),  # Lower ground bridge below slot
            (48.5, 26.5, 51.5, 38.5), # Upper ground bridge above slot
        ],
    )

    # 2. Top Layer 3V3 copper pour around U1 power distribution region
    b.pour(
        "pour_top_3v3",
        "3V3",
        1,
        "TOP_3V3",
        1,
        (30.0, 22.0, 46.5, 29.0),
        [
            (30.0, 22.0, 46.5, 29.0),
        ],
    )

    # 3. Top Layer GND copper pour on lower region and over SWCLK bottom-layer segment
    b.pour(
        "pour_top_gnd",
        "GND",
        1,
        "TOP_GND",
        2,
        (6.0, 2.0, 56.0, 19.8),
        [
            (6.0, 2.0, 56.0, 8.0),
            (47.8, 13.0, 54.0, 19.8),
        ],
    )

    # --- Power Rail +5V Routing (USB1 -> C1/C2 -> narrow bottleneck -> via -> LDO1 & J1) ---
    usb_5v = pad_pos(usb_x, usb_y, "fp_usbc_ref", "1")
    c1_5v = pad_pos(12.0, 25.5, "fp_smd_0805", "1")
    c2_5v = pad_pos(15.0, 24.5, "fp_smd_0603", "1")
    ldo_vin = pad_pos(ldo_x, ldo_y, "fp_ldo_sot223", "1")
    j1_5v = pad_pos(j1_x, j1_y, "fp_hdr_1x6", "1")

    # Wide entry from USB1 to C1
    b.polyline("t_5v_in", "+5V", 1, [usb_5v, (9.5, 24.0), (11.0, 25.5), c1_5v], 1.0)
    # Narrow bottleneck segment between C1 and C2 (produces clear +5V thermal & IR hotspot)
    b.polyline("t_5v_neck", "+5V", 1, [c1_5v, (12.5, 25.5), (13.8, 24.5), c2_5v], 0.25)
    # Transition via to Bottom Layer and back to LDO1 VIN
    b.via("v_5v_1", "+5V", 14.5, 26.5, hole_mm=0.30, dia_mm=0.60)
    b.via("v_5v_2", "+5V", 16.7, 26.5, hole_mm=0.30, dia_mm=0.60)
    b.trace("t_5v_v1_top", "+5V", 1, c2_5v[0], c2_5v[1], 14.5, 26.5, 0.30)
    b.trace("t_5v_bot_hop", "+5V", 2, 14.5, 26.5, 16.7, 26.5, 0.30)
    b.polyline("t_5v_to_ldo", "+5V", 1, [(16.7, 26.5), ldo_vin], 0.60)
    # Branch to J1 pin 1 (+5V)
    b.polyline("t_5v_to_j1", "+5V", 1, [ldo_vin, (16.7, 33.0), (29.3, 33.0), j1_5v], 0.50)

    # --- Power Rail 3V3 Routing (LDO1 -> C3 -> narrow neck -> TOP_3V3 pour -> U1 VDD pins & headers) ---
    ldo_vout = pad_pos(ldo_x, ldo_y, "fp_ldo_sot223", "3")
    ldo_tab = pad_pos(ldo_x, ldo_y, "fp_ldo_sot223", "4")
    c3_3v3 = pad_pos(24.5, 25.5, "fp_smd_0805", "1")
    c4_3v3 = pad_pos(31.0, 25.0, "fp_smd_0603", "1")
    c5_3v3 = pad_pos(31.0, 21.5, "fp_smd_0603", "1")
    c6_3v3 = pad_pos(39.5, 12.5, "fp_smd_0603", "1")
    c7_3v3 = pad_pos(45.5, 22.5, "fp_smd_0603", "1")
    c8_3v3 = pad_pos(36.5, 27.5, "fp_smd_0603", "1")
    c9_3v3 = pad_pos(44.5, 27.5, "fp_smd_0603", "1")
    r1_3v3 = pad_pos(28.5, 21.0, "fp_smd_0603", "1")
    u1_vdd1 = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "1")
    u1_vdd16 = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "16")
    u1_vdd24 = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "24")
    u1_vdd32 = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "32")
    j1_3v3 = pad_pos(j1_x, j1_y, "fp_hdr_1x6", "2")
    j2_3v3 = pad_pos(j2_x, j2_y, "fp_hdr_1x4", "1")

    # Tie LDO1 VOUT and thermal TAB together, feed C3
    b.polyline("t_3v3_ldo", "3V3", 1, [ldo_tab, (21.3, 30.1), ldo_vout, c3_3v3], 0.90)
    # Intentional narrow 0.22 mm neck from C3 into TOP_3V3 pour (clear 3V3 electrothermal hotspot)
    b.polyline("t_3v3_neck", "3V3", 1, [c3_3v3, (26.8, 25.5), (28.5, 25.0), c4_3v3], 0.22)
    # Connect TOP_3V3 pour & decoupling caps to U1 VDD pins
    b.polyline("t_3v3_u1_1", "3V3", 1, [c4_3v3, (31.5, 23.0), u1_vdd1], 0.45)
    b.polyline("t_3v3_u1_32", "3V3", 1, [c8_3v3, u1_vdd32], 0.50)
    b.polyline("t_3v3_u1_24", "3V3", 1, [c7_3v3, u1_vdd24], 0.45)
    b.polyline("t_3v3_c5_r1", "3V3", 1, [c4_3v3, c5_3v3, r1_3v3], 0.35)
    b.polyline("t_3v3_c9", "3V3", 1, [c8_3v3, c9_3v3], 0.50)
    # Bottom-layer 3V3 feeder to lower U1 VDD pin 16 and C6 (via transitions)
    b.via("v_3v3_1", "3V3", 33.0, 24.0, hole_mm=0.30, dia_mm=0.60)
    b.via("v_3v3_2", "3V3", 41.5, 13.5, hole_mm=0.30, dia_mm=0.60)
    b.via("v_3v3_3", "3V3", 44.5, 24.0, hole_mm=0.30, dia_mm=0.60)
    b.polyline("t_3v3_bot_ring", "3V3", 2, [(33.0, 24.0), (33.0, 13.5), (41.5, 13.5), (44.5, 16.5), (44.5, 24.0)], 0.35)
    b.polyline("t_3v3_u1_16", "3V3", 1, [(41.5, 13.5), u1_vdd16, c6_3v3], 0.40)
    # 3V3 branches to J1 and J2
    b.polyline("t_3v3_j1", "3V3", 1, [c8_3v3, (35.5, 31.5), j1_3v3], 0.45)
    b.polyline("t_3v3_j2", "3V3", 1, [c9_3v3, (53.0, 27.5), (53.0, 23.81), j2_3v3], 0.40)

    # --- GND Connections & Stitching Vias ---
    gnd_pads = [
        pad_pos(usb_x, usb_y, "fp_usbc_ref", "2"),
        pad_pos(usb_x, usb_y, "fp_usbc_ref", "7"),
        pad_pos(usb_x, usb_y, "fp_usbc_ref", "8"),
        pad_pos(ldo_x, ldo_y, "fp_ldo_sot223", "2"),
        pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "2"),
        pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "15"),
        pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "23"),
        pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "31"),
        pad_pos(12.0, 25.5, "fp_smd_0805", "2"),
        pad_pos(15.0, 24.5, "fp_smd_0603", "2"),
        pad_pos(24.5, 25.5, "fp_smd_0805", "2"),
        pad_pos(31.0, 25.0, "fp_smd_0603", "2"),
        pad_pos(31.0, 21.5, "fp_smd_0603", "2"),
        pad_pos(39.5, 12.5, "fp_smd_0603", "2"),
        pad_pos(45.5, 22.5, "fp_smd_0603", "2"),
        pad_pos(36.5, 27.5, "fp_smd_0603", "2"),
        pad_pos(44.5, 27.5, "fp_smd_0603", "2"),
        pad_pos(25.5, 14.0, "fp_smd_0603", "2"),
        pad_pos(30.5, 14.0, "fp_smd_0603", "2"),
        pad_pos(41.5, 9.0, "fp_smd_0603", "2"),
        pad_pos(12.5, 15.5, "fp_smd_0603", "2"),
        pad_pos(12.5, 13.0, "fp_smd_0603", "2"),
    ]
    for idx, (gx, gy) in enumerate(gnd_pads):
        vx, vy = round(gx + 0.7, 3), round(gy - 0.7, 3)
        b.trace(f"t_gnd_pad_{idx}", "GND", 1, gx, gy, vx, vy, 0.35)
        b.via(f"v_gnd_pad_{idx}", "GND", vx, vy, hole_mm=0.30, dia_mm=0.60)

    # Distributed GND stitching via array
    stitch_pts = [
        (10.0, 5.0), (18.0, 5.0), (26.0, 5.0), (34.0, 5.0), (42.0, 5.0), (54.0, 5.0),
        (10.0, 34.0), (22.0, 34.0), (32.0, 34.0), (54.0, 34.0),
        (22.0, 11.0), (38.0, 20.0), (53.0, 14.0), (55.0, 12.0), (55.0, 29.0),
    ]
    for idx, (sx, sy) in enumerate(stitch_pts):
        b.via(f"v_gnd_stitch_{idx}", "GND", sx, sy, hole_mm=0.30, dia_mm=0.60)

    # --- Signal Routing ---
    # USB differential pair (USB1 -> R5/R6 -> U1)
    usb_dp = pad_pos(usb_x, usb_y, "fp_usbc_ref", "3")
    usb_dm = pad_pos(usb_x, usb_y, "fp_usbc_ref", "4")
    u1_dp = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "10")
    u1_dm = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "11")
    b.polyline("t_usb_dp", "USB_DP", 1, [usb_dp, (17.2, 19.5), (26.0, 19.5), (36.0, 13.5), u1_dp], 0.20)
    b.polyline("t_usb_dm", "USB_DM", 1, [usb_dm, (17.2, 17.5), (26.0, 17.5), (36.8, 13.5), u1_dm], 0.20)

    # CC1 / CC2 pull-downs
    b.polyline(
        "t_cc1",
        "USB_CC1",
        1,
        [pad_pos(usb_x, usb_y, "fp_usbc_ref", "5"), pad_pos(12.5, 15.5, "fp_smd_0603", "1")],
        0.20,
    )
    b.polyline(
        "t_cc2",
        "USB_CC2",
        1,
        [pad_pos(usb_x, usb_y, "fp_usbc_ref", "6"), pad_pos(12.5, 13.0, "fp_smd_0603", "1")],
        0.20,
    )

    # Crystal Y1 to U1 & load caps
    y1_1 = pad_pos(28.0, 17.0, "fp_xtal_2p", "1")
    y1_2 = pad_pos(28.0, 17.0, "fp_xtal_2p", "2")
    b.polyline(
        "t_xtal_in",
        "XTAL_IN",
        1,
        [pad_pos(25.5, 14.0, "fp_smd_0603", "1"), y1_1, pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "6")],
        0.20,
    )
    b.polyline(
        "t_xtal_out",
        "XTAL_OUT",
        1,
        [pad_pos(30.5, 14.0, "fp_smd_0603", "1"), y1_2, pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "7")],
        0.20,
    )

    # NRST and LED_DRV
    b.polyline(
        "t_nrst",
        "NRST",
        1,
        [pad_pos(28.5, 21.0, "fp_smd_0603", "2"), pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "5")],
        0.20,
    )
    b.polyline(
        "t_led_drv",
        "LED_DRV",
        1,
        [pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "12"), pad_pos(37.0, 9.0, "fp_smd_0603", "1")],
        0.20,
    )
    b.polyline(
        "t_led_a",
        "LED_A",
        1,
        [pad_pos(37.0, 9.0, "fp_smd_0603", "2"), pad_pos(41.5, 9.0, "fp_smd_0603", "1")],
        0.20,
    )

    # SWCLK / SWDIO from U1 to J2 (crossing the Bottom GND slot + layer transition via)
    u1_swclk = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "19")
    u1_swdio = pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "20")
    j2_swclk = pad_pos(j2_x, j2_y, "fp_hdr_1x4", "3")
    j2_swdio = pad_pos(j2_x, j2_y, "fp_hdr_1x4", "4")
    b.via("v_swclk", "SWCLK", 47.0, 18.8, hole_mm=0.30, dia_mm=0.60)
    b.polyline("t_swclk_top", "SWCLK", 1, [u1_swclk, (47.0, 18.8)], 0.20)
    b.polyline("t_swclk_bot", "SWCLK", 2, [(47.0, 18.8), (53.0, 18.8), j2_swclk], 0.20)
    b.polyline("t_swdio_top", "SWDIO", 1, [u1_swdio, (47.5, 20.6), (54.5, 20.6), (54.5, 16.19), j2_swdio], 0.20)

    # SPI & UART from U1 to J1
    b.polyline(
        "t_spi_clk",
        "SPI_CLK",
        1,
        [pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "25"), (43.5, 31.0), pad_pos(j1_x, j1_y, "fp_hdr_1x6", "4")],
        0.20,
    )
    b.polyline(
        "t_spi_mosi",
        "SPI_MOSI",
        1,
        [pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "26"), (46.0, 31.0), pad_pos(j1_x, j1_y, "fp_hdr_1x6", "5")],
        0.20,
    )
    b.polyline(
        "t_uart_tx",
        "UART_TX",
        1,
        [pad_pos(u1_x, u1_y, "fp_mcu_qfp32", "27"), (48.5, 31.0), pad_pos(j1_x, j1_y, "fp_hdr_1x6", "6")],
        0.20,
    )

    return b.text()


def build_epro2_bytes() -> bytes:
    """Return deterministic bytes of the Apache-2.0 ``.epro2`` ZIP archive."""
    import io

    epru_bytes = build_epru_text().encode("utf-8")
    project_meta = (
        json.dumps(
            {
                "name": "eprjphys_reference_2layer",
                "license": "Apache-2.0",
                "author": "EprjPhys Contributors",
                "format": "epro2",
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, payload in (
            ("project2.json", project_meta),
            ("eprjphys_reference_2layer.epru", epru_bytes),
        ):
            info = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Destination .epro2 path (default: src/eprjphys/demo/eprjphys_demo.epro2).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the existing archive differs from the freshly generated bytes.",
    )
    args = parser.parse_args(argv)

    expected = build_epro2_bytes()
    output_path: Path = args.output
    if args.check:
        if not output_path.is_file():
            print(f"ERROR: Missing demo board archive: {output_path}", file=sys.stderr)
            return 1
        if output_path.read_bytes() != expected:
            print(
                f"ERROR: {output_path} is stale. Run `python scripts/build_demo_board.py`.",
                file=sys.stderr,
            )
            return 1
        print(f"Demo board {output_path.name} is up to date ({len(expected):,} bytes).")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    changed = not output_path.is_file() or output_path.read_bytes() != expected
    if changed:
        output_path.write_bytes(expected)
    print(f"{'Wrote' if changed else 'Unchanged'} {output_path} ({len(expected):,} bytes).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
