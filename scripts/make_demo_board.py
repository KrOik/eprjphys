"""Generate the built-in EprjPhys demo board (``src/eprjphys/demo/eprjphys_demo.epro2``).

The board is a small 4-layer (Top / Inner1 GND / Inner2 GND / Bottom) 60 x 40 mm
design whose geometry deliberately plants three problems the panel can find and,
for the via-based ones, fix with one click:

1. ``+1V2`` core rail from U1 (DCDC) to U5 (MCU) runs through a 46 mm long 0.6 mm
   neck on the top layer -> IR-drop error (>= 5 %) with a concrete widen-trace target.
2. The same ``+1V2`` path changes layer through a single 0.32 mm via -> the via is
   overloaded at the rail's 1.5 A load (one-click: add parallel current vias).
3. ``USB_DP`` / ``USB_DM`` change from the top to the bottom layer through signal vias with
   no GND via nearby, so the return current cannot follow them from the Inner1 to the
   Inner2 reference plane (one-click: add GND stitching vias).

A ``power-intent.yaml`` sidecar declares the rail voltage/current and U1 -> U5 roles
so the panel's default rail, voltage and current are meaningful without user input.

Output is byte-for-byte deterministic (fixed zip timestamps, sorted records).

Usage::

    uv run python scripts/make_demo_board.py            # (re)write the committed files
    uv run python scripts/make_demo_board.py --check    # fail if committed files differ
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = REPO_ROOT / "src" / "eprjphys" / "demo"
BOARD_PATH = DEMO_DIR / "eprjphys_demo.epro2"
INTENT_PATH = DEMO_DIR / "power-intent.yaml"
INNER_NAME = "eprjphys_demo.epru"
BOARD_TITLE = "EprjPhys 示例板"
BOARD_UUID = "pcb_eprjphys_demo"
ZIP_DATE = (2026, 1, 1, 0, 0, 0)

MM = 1.0 / 0.0254  # mil per mm

# +1V2 core path geometry (mm). The neck is the planted IR-drop bottleneck; every other
# segment is wide enough to stay below the current-density warning limit at 1.5 A.
BOARD_W = 60.0
BOARD_H = 40.0
NECK_START_X = 4.0
NECK_END_X = 50.0
NECK_WIDTH = 0.6
FEED_WIDTH = 2.0
RAIL_Y = 30.0
VIA_X = NECK_END_X + 1.0
LOAD_X = BOARD_W - 3.0
USB_END_X = BOARD_W - 4.0
USB_VIA_X = 30.0


def mil(mm: float) -> float:
    """Convert mm to the mil units used by .epru records (rounded for determinism)."""
    return round(mm * MM, 3)


# EasyEDA Pro also consumes these records in the editor. Include the required
# graphical/rule properties even when they do not affect the physics adapter.
_PRIMITIVE_DEFAULTS: dict[str, Any] = {"groupId": "", "locked": False, "zIndex": 0}
_ATOM_DEFAULTS: dict[str, dict[str, Any]] = {
    "META": {"board": "", "parent": "", "source": "", "zIndex": None},
    "CANVAS": {
        "originX": 0,
        "originY": 0,
        "unit": "mm",
        "gridXSize": 10,
        "gridYSize": 10,
        "snapXSize": 10,
        "snapYSize": 10,
        "altSnapXSize": 0.1,
        "altSnapYSize": 0.1,
        "gridType": "GRID",
        "multiGridType": "NONE",
        "multiGridRatio": 5,
        "highlightValue": 0.5,
        "layerBrightness": "NORMAL",
    },
    "POLY": {**_PRIMITIVE_DEFAULTS, "netName": ""},
    "FILL": {**_PRIMITIVE_DEFAULTS, "width": 0},
    "LINE": _PRIMITIVE_DEFAULTS,
    "VIA": {
        "groupId": "",
        "locked": False,
        "ruleName": "",
        "topSolderExpansion": None,
        "bottomSolderExpansion": None,
    },
    "LAYER": {
        "activeColor": "#C83434",
        "inactiveColor": "#623434",
        "activateTransparency": 1,
        "inactiveTransparency": 0.5,
        "locked": False,
        "show": True,
    },
    "LAYER_PHYS": {"lossTangent": 0, "permittivity": 1, "isKeepIsland": False},
    "NET": {
        "netType": "",
        "retLine": True,
        "specialColor": "",
        "differentialName": "",
        "equalLengthGroupName": "",
        "isPositiveNet": False,
    },
    "COMPONENT": {**_PRIMITIVE_DEFAULTS, "attrs": {}, "footprintPrimitives": []},
    "PAD": {
        **_PRIMITIVE_DEFAULTS,
        "netName": "",
        "padAngle": 0,
        "specialPad": [],
        "padType": "NORMAL",
        "padLen": 0,
        "padOffsetX": 0,
        "padOffsetY": 0,
        "relativeAngle": 0,
        "topPasteExpansion": None,
        "bottomPasteExpansion": None,
        "topSolderExpansion": None,
        "bottomSolderExpansion": None,
        "connectMode": "DIRECT",
        "spokeWidth": 0,
        "spokeSpace": 0,
        "spokeAngle": 0,
    },
    "PAD_NET": {"padLen": 0},
    "ATTR": {
        "layerId": 3,
        "locked": False,
        "zIndex": 0,
        "x": 0,
        "y": 0,
        "angle": 0,
        "bold": False,
        "italic": False,
        "mirror": False,
        "reverse": False,
        "keyVisible": False,
        "valueVisible": False,
        "origin": "LEFT_BOTTOM",
        "fontFamily": "",
        "fontSize": 20,
        "expansion": 0,
        "strokeWidth": 2,
    },
}


class _Records:
    def __init__(self) -> None:
        self.ticket = 0
        self.lines: list[str] = []

    def add(self, rtype: str, payload: dict[str, Any], rid: str | None = None) -> None:
        self.ticket += 1
        payload = {**_ATOM_DEFAULTS.get(rtype, {}), **payload}
        head: dict[str, Any] = {"type": rtype, "ticket": self.ticket}
        if rid is not None:
            head["id"] = rid
        self.lines.append(
            json.dumps(head, separators=(",", ":"), ensure_ascii=False)
            + "||"
            + json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            + "|"
        )


def _rect_path(x0: float, y0: float, x1: float, y1: float) -> list[Any]:
    return [
        [
            mil(x0),
            mil(y0),
            "L",
            mil(x1),
            mil(y0),
            mil(x1),
            mil(y1),
            mil(x0),
            mil(y1),
            mil(x0),
            mil(y0),
        ]
    ]


def build_records() -> list[str]:
    r = _Records()

    # Footprints ---------------------------------------------------------------
    r.add("DOCHEAD", {"docType": "FOOTPRINT", "uuid": "fp_pwr"})
    r.add("META", {"title": "Demo Power", "description": "", "tags": []}, "META")
    r.add("CANVAS", {}, "CANVAS")
    # Large single power pad (2 x 2 mm) + GND pad, enough copper for a source/sink.
    r.add(
        "PAD",
        {
            "layerId": 1,
            "num": "1",
            "centerX": 0,
            "centerY": 0,
            "defaultPad": {"padType": "RECT", "width": mil(2.0), "height": mil(2.0)},
            "hole": None,
            "plated": True,
        },
        "fp_pwr_1",
    )
    r.add(
        "PAD",
        {
            "layerId": 1,
            "num": "2",
            "centerX": 0,
            "centerY": mil(-3.0),
            "defaultPad": {"padType": "RECT", "width": mil(1.2), "height": mil(1.2)},
            "hole": None,
            "plated": True,
        },
        "fp_pwr_2",
    )

    r.add("DOCHEAD", {"docType": "FOOTPRINT", "uuid": "fp_usb"})
    r.add("META", {"title": "Demo USB", "description": "", "tags": []}, "META")
    r.add("CANVAS", {}, "CANVAS")
    r.add(
        "PAD",
        {
            "layerId": 1,
            "num": "1",
            "centerX": 0,
            "centerY": mil(0.45),
            "defaultPad": {"padType": "RECT", "width": mil(0.6), "height": mil(0.4)},
            "hole": None,
            "plated": True,
        },
        "fp_usb_1",
    )
    r.add(
        "PAD",
        {
            "layerId": 1,
            "num": "2",
            "centerX": 0,
            "centerY": mil(-0.45),
            "defaultPad": {"padType": "RECT", "width": mil(0.6), "height": mil(0.4)},
            "hole": None,
            "plated": True,
        },
        "fp_usb_2",
    )

    # PCB document -------------------------------------------------------------
    r.add("DOCHEAD", {"docType": "PCB", "uuid": BOARD_UUID, "editVersion": "4.1.126"})
    r.add("META", {"title": BOARD_TITLE}, "META")
    r.add("CANVAS", {}, "CANVAS")
    layers = [
        (1, "TOP", "TopLayer"),
        (15, "PLANE", "Inner1_GND"),
        (16, "PLANE", "Inner2_GND"),
        (2, "BOTTOM", "BottomLayer"),
    ]
    for lid, ltype, name in layers:
        r.add(
            "LAYER",
            {"layerId": lid, "layerType": ltype, "layerName": name, "use": True},
            f'["LAYER",{lid}]',
        )
    # Stackup: 1 oz outer, 0.5 oz inner, FR4 prepreg/core.
    phys = [
        (1, 1000, 1.378, "", 0),
        (361, 1001, 7.874, "FR4", 4.4),
        (15, 1002, 0.689, "", 0),
        (362, 1003, 39.37, "FR4", 4.5),
        (16, 1004, 0.689, "", 0),
        (363, 1005, 7.874, "FR4", 4.4),
        (2, 1006, 1.378, "", 0),
    ]
    for pid, z, th, mat, eps in phys:
        payload: dict[str, Any] = {"zIndex": z, "thickness": th, "material": mat}
        if eps:
            payload["permittivity"] = eps
        r.add("LAYER_PHYS", payload, f'["LAYER_PHYS",{pid}]')

    r.add(
        "POLY",
        {
            "layerId": 11,
            "width": 10,
            "polyType": "BOARD_OUTLINE",
            # The LC rectangle starts at its upper-left corner in Y-up coordinates.
            "path": ["R", 0, mil(BOARD_H), mil(BOARD_W), mil(BOARD_H), 0],
        },
        "outline",
    )

    for net in ("+1V2", "GND", "USB_DP", "USB_DM", "+5V"):
        r.add("NET", {}, f'["NET","{net}"]')

    # 1 + 2) +1V2 core path: U1 (3, 30) top -> long thin neck -> single 0.2 mm via -> bottom
    # -> U5 (47, 30).
    seg = [
        (1, (3.0, RAIL_Y), (NECK_START_X, RAIL_Y), FEED_WIDTH, "p1v2_a"),
        (1, (NECK_START_X, RAIL_Y), (NECK_END_X, RAIL_Y), NECK_WIDTH, "p1v2_neck"),
        (1, (NECK_END_X, RAIL_Y), (VIA_X, RAIL_Y), FEED_WIDTH, "p1v2_b"),
        (2, (VIA_X, RAIL_Y), (LOAD_X, RAIL_Y), FEED_WIDTH, "p1v2_c"),
    ]
    for lid, (x0, y0), (x1, y1), w, rid in seg:
        r.add(
            "LINE",
            {
                "layerId": lid,
                "netName": "+1V2",
                "startX": mil(x0),
                "startY": mil(y0),
                "endX": mil(x1),
                "endY": mil(y1),
                "width": mil(w),
            },
            rid,
        )
    # Single via carrying the whole rail current (rated below 1.5 A).
    r.add(
        "VIA",
        {
            "netName": "+1V2",
            "centerX": mil(VIA_X),
            "centerY": mil(RAIL_Y),
            "holeDiameter": mil(0.32),
            "viaDiameter": mil(0.65),
            "viaType": "NORMAL",
        },
        "v_1v2",
    )
    # Copper landing islands around the via so parallel current vias have room.
    r.add(
        "FILL",
        {
            "layerId": 2,
            "netName": "+1V2",
            "fillStyle": "SOLID",
            "path": _rect_path(VIA_X - 1.0, RAIL_Y - 1.5, VIA_X + 4.0, RAIL_Y + 1.5),
        },
        "f_1v2_bot",
    )
    r.add(
        "FILL",
        {
            "layerId": 1,
            "netName": "+1V2",
            "fillStyle": "SOLID",
            "path": _rect_path(VIA_X - 1.0, RAIL_Y - 1.5, VIA_X + 1.5, RAIL_Y + 1.5),
        },
        "f_1v2_top",
    )

    # Solid GND reference planes on both inner layers.
    for lid, rid in ((15, "f_gnd_in1"), (16, "f_gnd_in2")):
        r.add(
            "FILL",
            {
                "layerId": lid,
                "netName": "GND",
                "fillStyle": "SOLID",
                "path": _rect_path(1.0, 1.0, BOARD_W - 1.0, BOARD_H - 1.0),
            },
            rid,
        )

    # 3) USB pair: J1 (4, 12) on top -> fan out -> signal vias at USB_VIA_X -> bottom ->
    # U6 (USB_END_X, 12). The top layer references Inner1 GND, the bottom layer Inner2 GND, and
    # no GND via sits next to the signal vias, so the return current has no path to follow
    # the signal between planes.
    vx = USB_VIA_X
    usb = [
        # (net, layer, start, end)
        ("USB_DP", 1, (4.0, 12.2), (vx - 1.0, 12.2)),
        ("USB_DP", 1, (vx - 1.0, 12.2), (vx, 12.8)),
        ("USB_DP", 2, (vx, 12.8), (vx + 1.0, 12.2)),
        ("USB_DP", 2, (vx + 1.0, 12.2), (USB_END_X, 12.2)),
        ("USB_DM", 1, (4.0, 11.8), (vx - 1.0, 11.8)),
        ("USB_DM", 1, (vx - 1.0, 11.8), (vx, 11.2)),
        ("USB_DM", 2, (vx, 11.2), (vx + 1.0, 11.8)),
        ("USB_DM", 2, (vx + 1.0, 11.8), (USB_END_X, 11.8)),
    ]
    for idx, (net, lid, (x0, y0), (x1, y1)) in enumerate(usb):
        r.add(
            "LINE",
            {
                "layerId": lid,
                "netName": net,
                "startX": mil(x0),
                "startY": mil(y0),
                "endX": mil(x1),
                "endY": mil(y1),
                "width": mil(0.2),
            },
            f"usb_{idx}",
        )
    for net, y, rid in (("USB_DP", 12.8, "v_usb_dp"), ("USB_DM", 11.2, "v_usb_dm")):
        r.add(
            "VIA",
            {
                "netName": net,
                "centerX": mil(vx),
                "centerY": mil(y),
                "holeDiameter": mil(0.32),
                "viaDiameter": mil(0.65),
                "viaType": "NORMAL",
            },
            rid,
        )

    # +5V input trace (healthy) so the rail list is realistic.
    r.add(
        "LINE",
        {
            "layerId": 1,
            "netName": "+5V",
            "startX": mil(4.0),
            "startY": mil(36.0),
            "endX": mil(5.0),
            "endY": mil(36.0),
            "width": mil(1.0),
        },
        "p5v",
    )

    # Components ---------------------------------------------------------------
    comps = [
        (
            "c_u1",
            "U1",
            "fp_pwr",
            1,
            3.0,
            RAIL_Y,
            [("1", "fp_pwr_1", "+1V2"), ("2", "fp_pwr_2", "GND")],
        ),
        (
            "c_u5",
            "U5",
            "fp_pwr",
            2,
            LOAD_X,
            RAIL_Y,
            [("1", "fp_pwr_1", "+1V2"), ("2", "fp_pwr_2", "GND")],
        ),
        (
            "c_j1",
            "J1",
            "fp_usb",
            1,
            4.0,
            12.0,
            [("1", "fp_usb_1", "USB_DP"), ("2", "fp_usb_2", "USB_DM")],
        ),
        (
            "c_u5u",
            "U6",
            "fp_usb",
            2,
            USB_END_X,
            12.0,
            [("1", "fp_usb_1", "USB_DM"), ("2", "fp_usb_2", "USB_DP")],
        ),
        (
            "c_j2",
            "J2",
            "fp_pwr",
            1,
            4.0,
            36.0,
            [("1", "fp_pwr_1", "+5V"), ("2", "fp_pwr_2", "GND")],
        ),
    ]
    for cid, ref, fp, lid, x, y, pads in comps:
        r.add("COMPONENT", {"layerId": lid, "x": mil(x), "y": mil(y), "angle": 0}, cid)
        r.add("ATTR", {"parentId": cid, "key": "Designator", "value": ref}, f"{cid}_d")
        r.add("ATTR", {"parentId": cid, "key": "Footprint", "value": fp}, f"{cid}_f")
        for num, pad_id, net in pads:
            r.add("PAD_NET", {"padNet": net}, f'["PAD_NET","{cid}","{num}","{pad_id}"]')
    return r.lines


INTENT_YAML = """\
# EprjPhys 示例板电源意图（随示例板一起加载）
schema_version: 1
rails:
  - net: +1V2
    nominal_voltage_v: 1.2
    max_current_a: 1.5
    source_refs: [U1]
    load_refs: [U5]
    note: 示例：DCDC U1 给 MCU U5 内核供电，满载 1.5 A
  - net: +5V
    nominal_voltage_v: 5.0
    max_current_a: 0.5
    source_refs: [J2]
    load_refs: [U1]
"""


def build_board_bytes() -> bytes:
    text = "\n".join(build_records()) + "\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = {
            "title": BOARD_TITLE,
            "editorVersion": "4.1.126",
            "cbb_project": False,
        }
        for name, content in (
            (INNER_NAME, text),
            ("project2.json", json.dumps(manifest, ensure_ascii=False)),
        ):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.create_system = 0
            zf.writestr(info, content.encode("utf-8"))
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the built-in EprjPhys demo board.")
    parser.add_argument("--check", action="store_true", help="verify committed files")
    args = parser.parse_args(argv)
    board = build_board_bytes()
    intent = INTENT_YAML.encode("utf-8")
    if args.check:
        ok = (
            BOARD_PATH.is_file()
            and BOARD_PATH.read_bytes() == board
            and INTENT_PATH.is_file()
            and INTENT_PATH.read_text(encoding="utf-8") == INTENT_YAML
        )
        print("demo board up to date" if ok else "demo board is stale; re-run the generator")
        return 0 if ok else 1
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    BOARD_PATH.write_bytes(board)
    INTENT_PATH.write_bytes(intent)
    print(f"wrote {BOARD_PATH.relative_to(REPO_ROOT)} ({len(board)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
