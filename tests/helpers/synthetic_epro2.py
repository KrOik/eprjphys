"""Deterministic Apache-2.0 procedural ``.epro2`` archive factory for CI tests.

Reuses the ``_EpruBuilder`` JSON-lines record format from
``scripts/build_demo_board.py`` to synthesize valid multi-document JLC V3
``.epro2`` ZIP archives at test runtime under pytest temporary directories.
Zero proprietary data or tracked binary fixtures are required.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MM_TO_MIL = 1.0 / 0.0254
MM_TO_POURED_10MIL = MM_TO_MIL / 10.0
_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)

# JLC schematic electrical type codes (see jlc_schematic_geom._ELECTRICAL_TYPE_MAP)
ELEC_INPUT = 1
ELEC_OUTPUT = 2
ELEC_BIDIR = 3
ELEC_POWER = 4
ELEC_PASSIVE = 5
ELEC_UNSPEC = 0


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


class EpruBuilder:
    """Minimal deterministic ``.epru`` record stream builder (Apache-2.0)."""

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
                "layerId": 12,
                "num": num,
                "centerX": _mil(cx_mm),
                "centerY": _mil(cy_mm),
                "defaultPad": {
                    "padType": "ELLIPSE",
                    "width": _mil(dia_mm),
                    "height": _mil(dia_mm),
                },
                "hole": {"holeType": "ROUND", "diameter": _mil(hole_mm)},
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
        value: str = "",
        angle: float = 0.0,
        layer_id: int = 1,
        package: str | None = None,
        pin_nets: dict[str, str] | None = None,
        pad_id_map: dict[str, str] | None = None,
        extra_attrs: dict[str, str] | None = None,
        include_name_attr: bool = True,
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
        ]
        if value:
            attrs.append(("Value", value))
            if include_name_attr:
                attrs.append(("Name", value))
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


@dataclass(frozen=True)
class PinSpec:
    """Schematic + PCB pin specification for a synthetic component."""

    num: str
    name: str
    net: str
    electric: int = ELEC_PASSIVE


@dataclass(frozen=True)
class PartSpec:
    """Declarative specification for a synthetic component in both schematic and PCB."""

    refdes: str
    value: str
    x_mm: float
    y_mm: float
    pins: tuple[PinSpec, ...]
    footprint: str = "SMD-2P"
    symbol: str = ""
    model: str = ""
    supplier_part: str = ""
    package: str = ""
    description: str = ""
    pcb_value: str | None = None  # None -> use value; "" -> leave PCB value blank
    layer_id: int = 1
    pad_pitch_mm: float = 0.8
    page: str = "Main"
    extra_device_attrs: dict[str, str] = field(default_factory=dict)


def _write_epro2_zip(dest: Path, project_name: str, members: list[tuple[str, bytes]]) -> Path:
    """Write a deterministic Apache-2.0 ``.epro2`` ZIP archive to *dest*."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    meta = (
        json.dumps(
            {
                "name": project_name,
                "license": "Apache-2.0",
                "author": "EprjPhys Synthetic Test Factory",
                "format": "epro2",
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for arcname, payload in [("project2.json", meta), *members]:
            info = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
    dest.write_bytes(buf.getvalue())
    return dest


def _add_stackup_and_outline(
    b: EpruBuilder,
    *,
    width_mm: float,
    height_mm: float,
    four_layer: bool = False,
) -> None:
    if four_layer:
        layers = [
            (1, "TOP", "Top Layer"),
            (15, "INNER", "Inner1"),
            (16, "INNER", "Inner2"),
            (2, "BOTTOM", "Bottom Layer"),
        ]
        phys = [
            (1, 1.378, "Copper", None, 1000),
            (361, 7.874, "FR4", 4.5, 1001),
            (15, 0.689, "Copper", None, 1002),
            (362, 41.929, "FR4", 4.5, 1003),
            (16, 0.689, "Copper", None, 1004),
            (363, 7.874, "FR4", 4.5, 1005),
            (2, 1.378, "Copper", None, 1006),
        ]
    else:
        layers = [
            (1, "TOP", "Top Layer"),
            (2, "BOTTOM", "Bottom Layer"),
        ]
        phys = [
            (1, 1.378, "Copper", None, 1000),
            (361, 62.992, "FR4", 4.5, 1001),
            (2, 1.378, "Copper", None, 1002),
        ]
    for lid, ltype, lname in layers:
        b.rec(
            "LAYER",
            {"layerId": lid, "layerType": ltype, "layerName": lname, "use": True},
            rec_id=f'["LAYER",{lid}]',
        )
    for pid, thk, mat, er, zidx in phys:
        payload: dict[str, Any] = {"thickness": thk, "material": mat, "zIndex": zidx}
        if er is not None:
            payload["permittivity"] = er
        b.rec("LAYER_PHYS", payload, rec_id=f'["LAYER_PHYS",{pid}]')

    b.rec(
        "LAYER",
        {"layerId": 11, "layerType": "OUTLINE", "layerName": "BoardOutLine", "use": True},
        rec_id='["LAYER",11]',
    )
    corners = [(0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm)]
    for idx in range(4):
        x0, y0 = corners[idx]
        x1, y1 = corners[(idx + 1) % 4]
        b.rec(
            "LINE",
            {
                "layerId": 11,
                "startX": _mil(x0),
                "startY": _mil(y0),
                "endX": _mil(x1),
                "endY": _mil(y1),
                "width": _mil(0.15),
            },
            rec_id=f"outline_{idx}",
        )


def _pad_offsets_for_pins(pins: tuple[PinSpec, ...], pitch_mm: float = 0.8) -> dict[str, tuple[float, float]]:
    """Compute deterministic non-overlapping local pad offsets (mm) for a component."""
    n = len(pins)
    if n <= 2:
        half = max(pitch_mm, 0.8)
        return {
            p.num: (-half if idx == 0 else half, 0.0)
            for idx, p in enumerate(pins)
        }
    cols = max(2, (n + 1) // 2)
    offsets: dict[str, tuple[float, float]] = {}
    for idx, p in enumerate(pins):
        row = idx // cols
        col = idx % cols
        ox = (col - (cols - 1) / 2.0) * pitch_mm
        oy = (0.5 - row) * max(pitch_mm * 1.5, 1.2)
        offsets[p.num] = (round(ox, 4), round(oy, 4))
    return offsets


def _append_pcb_document(
    b: EpruBuilder,
    *,
    pcb_uuid: str,
    title: str,
    board_id: str,
    parts: list[PartSpec],
    width_mm: float = 80.0,
    height_mm: float = 50.0,
    four_layer: bool = False,
    traces: list[tuple[str, int, float, float, float, float, float]] | None = None,
    vias: list[tuple[str, float, float, float, float]] | None = None,
    pours: list[tuple[str, int, tuple[float, float, float, float]]] | None = None,
    include_footprints: bool = True,
) -> dict[tuple[str, str], tuple[float, float]]:
    """Emit FOOTPRINT records + a PCB document and return global ``(refdes, pin_num) -> (x, y)``."""
    pad_xy: dict[tuple[str, str], tuple[float, float]] = {}
    fp_registry: dict[str, dict[str, tuple[float, float]]] = {}

    if include_footprints:
        for part in parts:
            fp_key = f"fp_{part.refdes}_{part.footprint}"
            offsets = _pad_offsets_for_pins(part.pins, pitch_mm=part.pad_pitch_mm)
            fp_registry[part.refdes] = offsets
            b.dochead("FOOTPRINT", fp_key)
            pad_w = min(0.55, max(0.25, part.pad_pitch_mm * 0.55))
            pad_h = min(0.65, max(0.25, part.pad_pitch_mm * 0.65))
            for p in part.pins:
                ox, oy = offsets[p.num]
                b.pad_smd(f"p{p.num}", p.num, ox, oy, pad_w, pad_h)

    b.dochead("PCB", pcb_uuid, editVersion="4.1.126")
    b.rec("META", {"title": title, "board": board_id}, rec_id="META")
    _add_stackup_and_outline(b, width_mm=width_mm, height_mm=height_mm, four_layer=four_layer)

    for idx, part in enumerate(parts):
        fp_key = f"fp_{part.refdes}_{part.footprint}"
        offsets = fp_registry.get(part.refdes) or _pad_offsets_for_pins(part.pins, part.pad_pitch_mm)
        for p in part.pins:
            ox, oy = offsets[p.num]
            pad_xy[(part.refdes, p.num)] = (round(part.x_mm + ox, 4), round(part.y_mm + oy, 4))
        pcb_val = part.value if part.pcb_value is None else part.pcb_value
        extra_attrs: dict[str, str] = {}
        if part.footprint:
            extra_attrs["Package"] = part.package or part.footprint
        b.component(
            f"cmp_{pcb_uuid}_{idx}",
            part.refdes,
            fp_key,
            part.x_mm,
            part.y_mm,
            value=pcb_val,
            layer_id=part.layer_id,
            package=None,
            pin_nets={p.num: p.net for p in part.pins if p.net},
            extra_attrs=extra_attrs or None,
            include_name_attr=bool(pcb_val),
        )

    if traces:
        for idx, (net, lid, x0, y0, x1, y1, w) in enumerate(traces):
            b.trace(f"tr_{pcb_uuid}_{idx}", net, lid, x0, y0, x1, y1, w)

    if vias:
        for idx, (net, vx, vy, hole, dia) in enumerate(vias):
            b.via(f"via_{pcb_uuid}_{idx}", net, vx, vy, hole_mm=hole, dia_mm=dia)

    if pours:
        for idx, (net, lid, rect) in enumerate(pours):
            b.pour(
                f"pour_{pcb_uuid}_{idx}",
                net,
                lid,
                f"{net}_POUR_{idx}",
                idx + 1,
                rect,
                [rect],
            )

    return pad_xy


def _append_schematic_documents(
    b: EpruBuilder,
    *,
    sch_uuid: str,
    board_id: str,
    parts: list[PartSpec],
) -> None:
    """Emit ``SCH``, ``DEVICE``, ``SYMBOL``, and ``SCH_PAGE`` records for *parts*."""
    b.dochead("SCH", sch_uuid)
    b.rec("META", {"title": f"SCH_{board_id}", "board": board_id}, rec_id="META_SCH")
    sch_tag = hashlib.sha256(sch_uuid.encode("utf-8")).hexdigest()[:8]

    pages: dict[str, list[PartSpec]] = {}
    for idx, part in enumerate(parts):
        pages.setdefault(part.page, []).append(part)
        sym_uid = f"sym_{sch_tag}_{idx}"
        dev_uid = f"dev_{sch_tag}_{idx}"
        part_key = f"{sym_uid}.1"
        sym_title = part.symbol or part.model or part.value or part.refdes

        # DEVICE record carrying clean MPN / model / supplier_part / footprint metadata
        dev_attrs: dict[str, str] = {
            "Symbol": sym_uid,
            "Footprint": part.footprint,
            "Value": part.value,
            "Name": part.model or part.value or part.refdes,
        }
        if part.model:
            dev_attrs["Manufacturer Part"] = part.model
        if part.supplier_part:
            dev_attrs["Supplier Part"] = part.supplier_part
        if part.package:
            dev_attrs["Package"] = part.package
        if part.description:
            dev_attrs["Description"] = part.description
        dev_attrs.update(part.extra_device_attrs)
        b.dochead("DEVICE", dev_uid)
        b.rec(
            "META",
            {
                "title": part.model or part.value or part.refdes,
                "symbol": sym_uid,
                "footprint": part.footprint,
                "attributes": dev_attrs,
            },
            rec_id=f"dmeta_{idx}",
        )

        # SYMBOL record with exact pin numbers, names, and electrical types (length=0 -> exact tip)
        b.dochead("SYMBOL", sym_uid)
        b.rec("META", {"title": sym_title}, rec_id=f"smeta_{idx}")
        b.rec("PART", {"title": sym_title}, rec_id=part_key)
        for p_idx, pin in enumerate(part.pins):
            pid = f"sp_{idx}_{p_idx}"
            py = p_idx * 10
            b.rec(
                "PIN",
                {
                    "partId": part_key,
                    "x": 0,
                    "y": py,
                    "length": 0,
                    "rotation": 0,
                    "electric": pin.electric,
                    "number": pin.num,
                    "name": pin.name,
                },
                rec_id=pid,
            )

    # Emit one SCH_PAGE per logical page name
    part_index = {part.refdes: idx for idx, part in enumerate(parts)}
    for p_idx, (page_title, page_parts) in enumerate(pages.items()):
        pg_uid = f"pg_{sch_uuid}_{p_idx}"
        b.dochead("SCH_PAGE", pg_uid)
        b.rec("META", {"title": page_title, "schematic": sch_uuid}, rec_id=f"pmeta_{p_idx}")
        for local_i, part in enumerate(page_parts):
            g_idx = part_index[part.refdes]
            sym_uid = f"sym_{sch_tag}_{g_idx}"
            dev_uid = f"dev_{sch_tag}_{g_idx}"
            cid = f"sc_{g_idx}"
            cx = 100 + (local_i % 10) * 120
            cy = 100 + (local_i // 10) * 200
            b.rec(
                "COMPONENT",
                {
                    "partId": f"{sym_uid}.1",
                    "symbol": sym_uid,
                    "device": dev_uid,
                    "x": cx,
                    "y": cy,
                    "rotation": 0,
                    "isMirror": False,
                },
                rec_id=cid,
            )
            comp_attrs = [
                ("Designator", part.refdes),
                ("Value", part.value),
                ("Footprint", part.footprint),
                ("Symbol", sym_uid),
                ("Device", dev_uid),
            ]
            if part.model:
                comp_attrs.append(("Manufacturer Part", part.model))
            if part.supplier_part:
                comp_attrs.append(("Supplier Part", part.supplier_part))
            if part.description:
                comp_attrs.append(("Description", part.description))
            for a_i, (k, v) in enumerate(comp_attrs):
                b.rec("ATTR", {"parentId": cid, "key": k, "value": v}, rec_id=f"sa_{g_idx}_{a_i}")
            for pin_i, pin in enumerate(part.pins):
                if not pin.net:
                    continue
                px = cx
                py = cy + pin_i * 10
                b.rec(
                    "WIRE",
                    {"dots": [px, py, px + 20, py], "net": pin.net},
                    rec_id=f"w_{g_idx}_{pin_i}",
                )


def _p2(refdes: str, value: str, x: float, y: float, n1: str, n2: str, **kw: Any) -> PartSpec:
    """Shorthand for a 2-pin passive component."""
    return PartSpec(
        refdes=refdes,
        value=value,
        x_mm=x,
        y_mm=y,
        pins=(PinSpec("1", "1", n1, ELEC_PASSIVE), PinSpec("2", "2", n2, ELEC_PASSIVE)),
        **kw,
    )


# ---------------------------------------------------------------------------
# Archetype 1: Multi-revision + Multi-hop MCU board (S02 counterpart)
# ---------------------------------------------------------------------------


def build_multi_rev_mcu_epro2(dest: Path) -> Path:
    """Synthesize a multi-revision MCU ``.epro2`` archive.

    Contains:
    - PCB 1 (``Main_MCU_RevA``): schematic-linked GD32 MCU + CH340N USB-UART
      bridge + LDO1 (+5V -> 3V3) + crystals X1/X2 + headers H2/H3/H4 + NRST
      shunt path (C5/R4) + decoupling caps.
    - PCB 2 (``Standalone_RevB``): standalone unlinked revision to verify
      ``topology_sources(..., document_uuid=...)`` fallback isolation.
    """
    parts: list[PartSpec] = [
        PartSpec(
            refdes="USB1",
            value="USB-C",
            model="TYPE-C-16P",
            footprint="USB-C-SMD_TYPE-C-16P",
            x_mm=6.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "VBUS", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "D+", "USB_D+", ELEC_BIDIR),
                PinSpec("4", "D-", "USB_D-", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="LDO1",
            value="AMS1117-3.3",
            model="AMS1117-3.3",
            footprint="SOT-223",
            x_mm=18.0,
            y_mm=38.0,
            pins=(
                PinSpec("1", "GND", "GND", ELEC_POWER),
                PinSpec("2", "VOUT", "3V3", ELEC_POWER),
                PinSpec("3", "VIN", "+5V", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U2",
            value="CH340N",
            model="CH340N",
            supplier_part="C2977777",
            footprint="SOP-8",
            description="USB 转串口",
            x_mm=20.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "UD+", "USB_D+", ELEC_BIDIR),
                PinSpec("2", "UD-", "USB_D-", ELEC_BIDIR),
                PinSpec("3", "GND", "GND", ELEC_POWER),
                PinSpec("4", "VCC", "3V3", ELEC_POWER),
                PinSpec("5", "TXD", "PA10/USART0_RX", ELEC_OUTPUT),
                PinSpec("6", "RXD", "PA9/USART0_TX", ELEC_INPUT),
            ),
        ),
        PartSpec(
            refdes="U1",
            value="GD32E230C8T6",
            model="GD32E230C8T6",
            footprint="LQFP-48",
            description="微控制器",
            x_mm=42.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "VDD", "3V3", ELEC_POWER),
                PinSpec("2", "VSS", "GND", ELEC_POWER),
                PinSpec("3", "PA9/USART0_TX", "PA9/USART0_TX", ELEC_BIDIR),
                PinSpec("4", "PA10/USART0_RX", "PA10/USART0_RX", ELEC_BIDIR),
                PinSpec("5", "OSC_IN", "HSE_IN", ELEC_INPUT),
                PinSpec("6", "OSC_OUT", "HSE_OUT", ELEC_OUTPUT),
                PinSpec("7", "OSC32_IN", "LSE_IN", ELEC_INPUT),
                PinSpec("8", "OSC32_OUT", "LSE_OUT", ELEC_OUTPUT),
                PinSpec("9", "PA0", "HDR2_SIG", ELEC_BIDIR),
                PinSpec("10", "NRST", "NRST", ELEC_BIDIR),
                PinSpec("11", "PA1", "HDR3_SIG", ELEC_BIDIR),
                PinSpec("12", "PA2", "HDR4_SIG", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="X1",
            value="8MHz",
            model="8MHz",
            footprint="SMD-3225",
            x_mm=34.0,
            y_mm=12.0,
            pins=(
                PinSpec("1", "XTAL1", "HSE_IN", ELEC_PASSIVE),
                PinSpec("2", "XTAL2", "HSE_OUT", ELEC_PASSIVE),
            ),
        ),
        PartSpec(
            refdes="X2",
            value="32.768kHz",
            model="32.768kHz",
            footprint="SMD-3215",
            x_mm=42.0,
            y_mm=12.0,
            pins=(
                PinSpec("1", "XTAL1", "LSE_IN", ELEC_PASSIVE),
                PinSpec("2", "XTAL2", "LSE_OUT", ELEC_PASSIVE),
            ),
        ),
        PartSpec(
            refdes="H2",
            value="HDR-1x4",
            footprint="HDR-TH_4P-P2.54",
            x_mm=65.0,
            y_mm=36.0,
            pins=(
                PinSpec("1", "3V3", "3V3", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "IO0", "HDR2_SIG", ELEC_BIDIR),
                PinSpec("4", "NRST", "NRST", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="H3",
            value="HDR-1x3",
            footprint="HDR-TH_3P-P2.54",
            x_mm=65.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "3V3", "3V3", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "IO1", "HDR3_SIG", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="H4",
            value="HDR-1x3",
            footprint="HDR-TH_3P-P2.54",
            x_mm=65.0,
            y_mm=14.0,
            pins=(
                PinSpec("1", "3V3", "3V3", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "IO2", "HDR4_SIG", ELEC_BIDIR),
            ),
        ),
        # +5V decoupling caps
        _p2("C1", "1uF", 12.0, 38.0, "+5V", "GND", footprint="C0603"),
        _p2("C2", "100nF", 14.0, 38.0, "+5V", "GND", footprint="C0603"),
        # 3V3 decoupling caps
        _p2("C3", "100nF", 24.0, 38.0, "3V3", "GND", footprint="C0603"),
        _p2("C4", "10uF", 26.0, 38.0, "3V3", "GND", footprint="C0603"),
        _p2("C6", "100nF", 38.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C7", "100nF", 40.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C8", "100nF", 42.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C9", "100nF", 44.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C10", "100nF", 46.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C11", "100nF", 48.0, 30.0, "3V3", "GND", footprint="C0603"),
        _p2("C12", "100nF", 50.0, 30.0, "3V3", "GND", footprint="C0603"),
        # NRST shunt capacitor and pull-up resistor
        _p2("C5", "100nF", 52.0, 34.0, "NRST", "GND", footprint="C0603"),
        _p2("R4", "10k", 55.0, 34.0, "NRST", "3V3", footprint="R0603"),
        # Crystal load caps
        _p2("C13", "20pF", 32.0, 8.0, "HSE_IN", "GND", footprint="C0603"),
        _p2("C15", "20pF", 36.0, 8.0, "HSE_OUT", "GND", footprint="C0603"),
        _p2("C14", "12pF", 40.0, 8.0, "LSE_IN", "GND", footprint="C0603"),
        _p2("C16", "12pF", 44.0, 8.0, "LSE_OUT", "GND", footprint="C0603"),
    ]

    # Standalone revision PCB (unlinked to schematic)
    standalone_parts = [
        _p2("R1", "10k", 10.0, 10.0, "3V3", "GND", footprint="R0603"),
        _p2("C1", "100nF", 16.0, 10.0, "3V3", "GND", footprint="C0603"),
    ]

    b = EpruBuilder()
    _append_schematic_documents(b, sch_uuid="sch_mcu_main", board_id="board_mcu_main", parts=parts)
    _append_pcb_document(
        b,
        pcb_uuid="pcb_mcu_main",
        title="Main_MCU_RevA",
        board_id="board_mcu_main",
        parts=parts,
        width_mm=80.0,
        height_mm=50.0,
    )
    _append_pcb_document(
        b,
        pcb_uuid="pcb_mcu_standalone",
        title="Standalone_RevB",
        board_id="board_mcu_standalone",
        parts=standalone_parts,
        width_mm=30.0,
        height_mm=20.0,
    )
    return _write_epro2_zip(dest, "synthetic_multi_rev_mcu", [("main.epru", b.text().encode("utf-8"))])


# ---------------------------------------------------------------------------
# Archetype 2: Isolated-power board with optocouplers & ideal diodes (S05)
# ---------------------------------------------------------------------------


def build_isolated_power_epro2(dest: Path) -> Path:
    """Synthesize an isolated-power USB isolator board with optocouplers and ideal diodes."""
    parts: list[PartSpec] = [
        PartSpec(
            refdes="USB1",
            value="USB-IN",
            footprint="USB-C-SMD",
            x_mm=6.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "VBUS", "VBUS_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "D+", "USB_UP_DP", ELEC_BIDIR),
                PinSpec("4", "D-", "USB_UP_DM", ELEC_BIDIR),
            ),
        ),
        _p2("F1", "500mA", 12.0, 38.0, "VBUS_IN", "VBUS_FUSED", footprint="F0805"),
        PartSpec(
            refdes="U8",
            value="LM66200",
            model="LM66200",
            description="理想二极管",
            footprint="SOT-23-6",
            x_mm=20.0,
            y_mm=38.0,
            pins=(
                PinSpec("1", "VIN", "VBUS_FUSED", ELEC_POWER),
                PinSpec("2", "VOUT", "5V_UP", ELEC_POWER),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U3",
            value="B0505S-1WR3",
            model="B0505S-1WR3",
            description="隔离电源",
            footprint="SIP-4",
            x_mm=36.0,
            y_mm=38.0,
            pins=(
                PinSpec("1", "VIN", "5V_UP", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "VOUT", "5V_DOWN", ELEC_POWER),
                PinSpec("4", "AGND", "AGND", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U9",
            value="LM66200",
            model="LM66200",
            description="理想二极管",
            footprint="SOT-23-6",
            x_mm=52.0,
            y_mm=38.0,
            pins=(
                PinSpec("1", "VIN", "5V_DOWN", ELEC_POWER),
                PinSpec("2", "VOUT", "5V_OUT_PRE", ELEC_POWER),
                PinSpec("3", "GND", "AGND", ELEC_POWER),
            ),
        ),
        _p2("F2", "500mA", 60.0, 38.0, "5V_OUT_PRE", "VBUS_OUT", footprint="F0805"),
        PartSpec(
            refdes="USB2",
            value="USB-A-OUTPUT",
            footprint="USB-A-OUTPUT-SMD",
            x_mm=70.0,
            y_mm=25.0,
            pins=(
                PinSpec("1", "VBUS", "VBUS_OUT", ELEC_POWER),
                PinSpec("2", "GND", "AGND", ELEC_POWER),
                PinSpec("3", "D+", "USB_DN_DP", ELEC_BIDIR),
                PinSpec("4", "D-", "USB_DN_DM", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="U1",
            value="USB_TXRX_UP",
            model="CH340N",
            footprint="SOP-16",
            x_mm=20.0,
            y_mm=22.0,
            pins=(
                PinSpec("1", "VCC", "5V_UP", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "D+", "USB_UP_DP", ELEC_BIDIR),
                PinSpec("4", "D-", "USB_UP_DM", ELEC_BIDIR),
                PinSpec("5", "TX1", "ISO_FWD_A0", ELEC_OUTPUT),
                PinSpec("6", "TX2", "ISO_FWD_B0", ELEC_OUTPUT),
                PinSpec("7", "RX1", "ISO_REV_A1", ELEC_INPUT),
                PinSpec("8", "RX2", "ISO_REV_B1", ELEC_INPUT),
            ),
        ),
        PartSpec(
            refdes="U2",
            value="USB_TXRX_DN",
            model="CH340N",
            footprint="SOP-16",
            x_mm=54.0,
            y_mm=22.0,
            pins=(
                PinSpec("1", "VCC", "5V_DOWN", ELEC_POWER),
                PinSpec("2", "GND", "AGND", ELEC_POWER),
                PinSpec("3", "D+", "USB_DN_DP", ELEC_BIDIR),
                PinSpec("4", "D-", "USB_DN_DM", ELEC_BIDIR),
                PinSpec("5", "RX1", "ISO_FWD_A2", ELEC_INPUT),
                PinSpec("6", "RX2", "ISO_FWD_B2", ELEC_INPUT),
                PinSpec("7", "TX1", "ISO_REV_A0", ELEC_OUTPUT),
                PinSpec("8", "TX2", "ISO_REV_B0", ELEC_OUTPUT),
            ),
        ),
        # Series resistor R3 and shunt C4/R2 on forward channel A (U1 -> R3 -> U4 -> U2)
        _p2("R3", "330R", 28.0, 28.0, "ISO_FWD_A0", "ISO_FWD_A1", footprint="R0603"),
        _p2("C4", "100pF", 30.0, 31.0, "ISO_FWD_A1", "GND", footprint="C0603"),
        _p2("R2", "4.7k", 44.0, 31.0, "ISO_FWD_A2", "5V_DOWN", footprint="R0603"),
        # Series resistor R6 on forward channel B so pass_series=False blocks ALL forward paths
        _p2("R6", "330R", 28.0, 24.0, "ISO_FWD_B0", "ISO_FWD_B1", footprint="R0603"),
        # Forward optocouplers U4, U6
        PartSpec(
            refdes="U4",
            value="6N137",
            model="6N137",
            description="光耦",
            footprint="SOP-8",
            x_mm=36.0,
            y_mm=28.0,
            pins=(
                PinSpec("2", "ANODE", "ISO_FWD_A1", ELEC_INPUT),
                PinSpec("3", "CATHODE", "GND", ELEC_POWER),
                PinSpec("5", "GND", "AGND", ELEC_POWER),
                PinSpec("6", "VO", "ISO_FWD_A2", ELEC_OUTPUT),
                PinSpec("8", "VCC", "5V_DOWN", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U6",
            value="6N137",
            model="6N137",
            description="光耦",
            footprint="SOP-8",
            x_mm=36.0,
            y_mm=22.0,
            pins=(
                PinSpec("2", "ANODE", "ISO_FWD_B1", ELEC_INPUT),
                PinSpec("3", "CATHODE", "GND", ELEC_POWER),
                PinSpec("5", "GND", "AGND", ELEC_POWER),
                PinSpec("6", "VO", "ISO_FWD_B2", ELEC_OUTPUT),
                PinSpec("8", "VCC", "5V_DOWN", ELEC_POWER),
            ),
        ),
        # Reverse optocouplers U5, U7
        PartSpec(
            refdes="U5",
            value="6N137",
            model="6N137",
            description="光耦",
            footprint="SOP-8",
            x_mm=36.0,
            y_mm=14.0,
            pins=(
                PinSpec("2", "ANODE", "ISO_REV_A0", ELEC_INPUT),
                PinSpec("3", "CATHODE", "AGND", ELEC_POWER),
                PinSpec("5", "GND", "GND", ELEC_POWER),
                PinSpec("6", "VO", "ISO_REV_A1", ELEC_OUTPUT),
                PinSpec("8", "VCC", "5V_UP", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U7",
            value="6N137",
            model="6N137",
            description="光耦",
            footprint="SOP-8",
            x_mm=36.0,
            y_mm=8.0,
            pins=(
                PinSpec("2", "ANODE", "ISO_REV_B0", ELEC_INPUT),
                PinSpec("3", "CATHODE", "AGND", ELEC_POWER),
                PinSpec("5", "GND", "GND", ELEC_POWER),
                PinSpec("6", "VO", "ISO_REV_B1", ELEC_OUTPUT),
                PinSpec("8", "VCC", "5V_UP", ELEC_POWER),
            ),
        ),
    ]

    b = EpruBuilder()
    _append_schematic_documents(b, sch_uuid="sch_iso", board_id="board_iso", parts=parts)
    _append_pcb_document(
        b,
        pcb_uuid="pcb_iso",
        title="Synthetic_Isolated_Power",
        board_id="board_iso",
        parts=parts,
        width_mm=80.0,
        height_mm=50.0,
    )
    return _write_epro2_zip(dest, "synthetic_isolated_power", [("main.epru", b.text().encode("utf-8"))])


# ---------------------------------------------------------------------------
# Archetype 3: Multi-buck FPGA board with oscillator + HDMI ESD (C05)
# ---------------------------------------------------------------------------


def build_fpga_buck_hdmi_epro2(dest: Path) -> Path:
    """Synthesize a multi-buck FPGA board with clock series resistor and HDMI ESD."""
    parts: list[PartSpec] = [
        PartSpec(
            refdes="J1",
            value="DC-IN",
            footprint="DC-IN-SMD",
            x_mm=6.0,
            y_mm=40.0,
            pins=(
                PinSpec("1", "VIN", "+5V_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
            ),
        ),
        # 3 buck converters off +5V_IN
        PartSpec(
            refdes="U32",
            value="SY8113BADC",
            model="SY8113BADC",
            description="降压转换器",
            footprint="SOT-23-6",
            x_mm=16.0,
            y_mm=42.0,
            pins=(
                PinSpec("1", "IN", "+5V_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "LX", "SW_1V0", ELEC_OUTPUT),
                PinSpec("4", "FB", "+1.0V", ELEC_INPUT),
            ),
        ),
        _p2("L18", "2.2uH", 22.0, 42.0, "SW_1V0", "+1.0V", footprint="IND-SMD_L4020"),
        PartSpec(
            refdes="U31",
            value="SY8113BADC",
            model="SY8113BADC",
            description="降压转换器",
            footprint="SOT-23-6",
            x_mm=16.0,
            y_mm=34.0,
            pins=(
                PinSpec("1", "IN", "+5V_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "LX", "SW_1V5", ELEC_OUTPUT),
                PinSpec("4", "FB", "+1.5V", ELEC_INPUT),
            ),
        ),
        _p2("L17", "2.2uH", 22.0, 34.0, "SW_1V5", "+1.5V", footprint="IND-SMD_L4020"),
        PartSpec(
            refdes="U2",
            value="SY8113BADC",
            model="SY8113BADC",
            description="降压转换器",
            footprint="SOT-23-6",
            x_mm=16.0,
            y_mm=26.0,
            pins=(
                PinSpec("1", "IN", "+5V_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "LX", "SW_3V3", ELEC_OUTPUT),
                PinSpec("4", "FB", "+3.3V", ELEC_INPUT),
            ),
        ),
        _p2("L2", "2.2uH", 22.0, 26.0, "SW_3V3", "+3.3V", footprint="IND-SMD_L4020"),
        # DDR VTT regulator
        PartSpec(
            refdes="U23",
            value="TPS51200",
            model="TPS51200",
            description="LDO",
            footprint="DFN-10",
            x_mm=16.0,
            y_mm=16.0,
            pins=(
                PinSpec("1", "VIN", "+1.5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "VO", "VTT_DRAM", ELEC_POWER),
            ),
        ),
        # Central FPGA U7
        PartSpec(
            refdes="U7",
            value="XC7A35T",
            model="XC7A35T",
            description="FPGA",
            footprint="FBGA-256",
            x_mm=46.0,
            y_mm=28.0,
            pins=(
                PinSpec("1", "VCCINT", "+1.0V", ELEC_POWER),
                PinSpec("2", "VCCAUX", "+1.5V", ELEC_POWER),
                PinSpec("3", "VCCO", "+3.3V", ELEC_POWER),
                PinSpec("4", "VTT", "VTT_DRAM", ELEC_POWER),
                PinSpec("5", "GND", "GND", ELEC_POWER),
                PinSpec("6", "SYSCLK", "FPGA_CLK_IN", ELEC_INPUT),
                PinSpec("7", "SPI_CLK", "SPI_CLK", ELEC_BIDIR),
                PinSpec("8", "SPI_MOSI", "SPI_MOSI", ELEC_BIDIR),
                PinSpec("9", "UART_TX", "UART_TX", ELEC_OUTPUT),
                PinSpec("10", "UART_RX", "UART_RX", ELEC_INPUT),
                PinSpec("11", "HDMI_DATA2_P", "HDMI_DATA2_P_INT", ELEC_OUTPUT),
                PinSpec("12", "HDMI_DATA2_N", "HDMI_DATA2_N_INT", ELEC_OUTPUT),
                PinSpec("13", "HDMI_DATA1_P", "HDMI_DATA1_P_INT", ELEC_OUTPUT),
                PinSpec("14", "HDMI_DATA1_N", "HDMI_DATA1_N_INT", ELEC_OUTPUT),
                PinSpec("15", "HDMI_DATA0_P", "HDMI_DATA0_P_INT", ELEC_OUTPUT),
                PinSpec("16", "HDMI_DATA0_N", "HDMI_DATA0_N_INT", ELEC_OUTPUT),
            ),
        ),
        # Companion MCU U1
        PartSpec(
            refdes="U1",
            value="STM32F103C8T6",
            model="STM32F103C8T6",
            description="微控制器",
            footprint="LQFP-48",
            x_mm=30.0,
            y_mm=12.0,
            pins=(
                PinSpec("1", "VDD", "+3.3V", ELEC_POWER),
                PinSpec("2", "VSS", "GND", ELEC_POWER),
                PinSpec("3", "SPI_CLK", "SPI_CLK", ELEC_BIDIR),
                PinSpec("4", "SPI_MOSI", "SPI_MOSI", ELEC_BIDIR),
                PinSpec("5", "UART_TX", "UART_RX", ELEC_OUTPUT),
                PinSpec("6", "UART_RX", "UART_TX", ELEC_INPUT),
            ),
        ),
        # Oscillator X3 -> R17 -> U7
        PartSpec(
            refdes="X3",
            value="50MHz",
            model="OSC-50MHz",
            footprint="OSC-SMD_3225",
            x_mm=46.0,
            y_mm=44.0,
            pins=(
                PinSpec("1", "VCC", "+3.3V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "OUT", "OSC_50M_RAW", ELEC_OUTPUT),
            ),
        ),
        _p2("R17", "33R", 46.0, 38.0, "OSC_50M_RAW", "FPGA_CLK_IN", footprint="R0603"),
        # 6 series coupling capacitors on HDMI lanes
        _p2("C21", "100nF", 56.0, 34.0, "HDMI_DATA2_P_INT", "HDMI_DATA2_P", footprint="C0402"),
        _p2("C22", "100nF", 56.0, 32.0, "HDMI_DATA2_N_INT", "HDMI_DATA2_N", footprint="C0402"),
        _p2("C23", "100nF", 56.0, 30.0, "HDMI_DATA1_P_INT", "HDMI_DATA1_P", footprint="C0402"),
        _p2("C24", "100nF", 56.0, 28.0, "HDMI_DATA1_N_INT", "HDMI_DATA1_N", footprint="C0402"),
        _p2("C25", "100nF", 56.0, 26.0, "HDMI_DATA0_P_INT", "HDMI_DATA0_P", footprint="C0402"),
        _p2("C26", "100nF", 56.0, 24.0, "HDMI_DATA0_N_INT", "HDMI_DATA0_N", footprint="C0402"),
        # Shunt ESD diodes D9, D10 on HDMI lines
        PartSpec(
            refdes="D9",
            value="SRV05-4",
            model="ESD0524P",
            footprint="DFN-10",
            x_mm=62.0,
            y_mm=33.0,
            pins=(
                PinSpec("1", "IO1", "HDMI_DATA2_P", ELEC_PASSIVE),
                PinSpec("2", "IO2", "HDMI_DATA2_N", ELEC_PASSIVE),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="D10",
            value="SRV05-4",
            model="ESD0524P",
            footprint="DFN-10",
            x_mm=62.0,
            y_mm=27.0,
            pins=(
                PinSpec("1", "IO1", "HDMI_DATA1_P", ELEC_PASSIVE),
                PinSpec("2", "IO2", "HDMI_DATA1_N", ELEC_PASSIVE),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
        ),
        # HDMI connector USB3 and expansion connector U20
        PartSpec(
            refdes="USB3",
            value="HDMI-A",
            footprint="HDMI-SMD_19P",
            x_mm=72.0,
            y_mm=28.0,
            pins=(
                PinSpec("1", "TMDS_D2+", "HDMI_DATA2_P", ELEC_INPUT),
                PinSpec("2", "TMDS_D2-", "HDMI_DATA2_N", ELEC_INPUT),
                PinSpec("3", "TMDS_D1+", "HDMI_DATA1_P", ELEC_INPUT),
                PinSpec("4", "TMDS_D1-", "HDMI_DATA1_N", ELEC_INPUT),
                PinSpec("5", "TMDS_D0+", "HDMI_DATA0_P", ELEC_INPUT),
                PinSpec("6", "TMDS_D0-", "HDMI_DATA0_N", ELEC_INPUT),
                PinSpec("7", "GND", "GND", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U20",
            value="CONN-HDR",
            footprint="CONN-HDR_10P",
            x_mm=72.0,
            y_mm=12.0,
            pins=(
                PinSpec("1", "VCC", "+3.3V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "SPI_CLK", "SPI_CLK", ELEC_BIDIR),
                PinSpec("4", "SPI_MOSI", "SPI_MOSI", ELEC_BIDIR),
            ),
        ),
        # Decaps
        _p2("C1", "10uF", 26.0, 42.0, "+1.0V", "GND", footprint="C0603"),
        _p2("C2", "10uF", 26.0, 34.0, "+1.5V", "GND", footprint="C0603"),
        _p2("C3", "10uF", 26.0, 26.0, "+3.3V", "GND", footprint="C0603"),
    ]

    b = EpruBuilder()
    _append_schematic_documents(b, sch_uuid="sch_fpga", board_id="board_fpga", parts=parts)
    _append_pcb_document(
        b,
        pcb_uuid="pcb_fpga",
        title="Synthetic_FPGA_Buck_HDMI",
        board_id="board_fpga",
        parts=parts,
        width_mm=85.0,
        height_mm=55.0,
        four_layer=True,
    )
    return _write_epro2_zip(dest, "synthetic_fpga_buck_hdmi", [("main.epru", b.text().encode("utf-8"))])


# ---------------------------------------------------------------------------
# Archetype 4: Scaled synthetic SoC board (>100 nodes, >30 power stages, A01)
# ---------------------------------------------------------------------------


def build_scaled_soc_epro2(dest: Path) -> Path:
    """Synthesize a scaled SoC board (>100 nodes, >30 power stages, radial decap rings)."""
    soc_x, soc_y = 70.0, 60.0
    parts: list[PartSpec] = [
        PartSpec(
            refdes="J1",
            value="DC-12V",
            footprint="DC-IN-SMD",
            x_mm=8.0,
            y_mm=10.0,
            pins=(
                PinSpec("1", "VIN", "+12V_IN", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
            ),
        ),
    ]

    soc_pins: list[PinSpec] = [PinSpec("1", "GND", "GND", ELEC_POWER)]
    pin_num = 2

    # 32 power rails (>30 stages): 2 rails at 0.85V + 30 rails at 1.0V..3.3V
    rail_names: list[str] = []
    for i in range(32):
        if i == 0:
            rname = "VDD_CPU_0V85"
        elif i == 1:
            rname = "VDD_NPU_0V85"
        else:
            rname = f"VDD_RAIL_{i:02d}_1V8"
        rail_names.append(rname)
        reg_ref = f"U{i + 1}"
        parts.append(
            PartSpec(
                refdes=reg_ref,
                value="SY8089A1",
                model="SY8089A1",
                description="降压转换器",
                footprint="SOT-23-5",
                x_mm=12.0 + (i % 8) * 14.0,
                y_mm=10.0 + (i // 8) * 6.0,
                pins=(
                    PinSpec("1", "IN", "+12V_IN", ELEC_POWER),
                    PinSpec("2", "GND", "GND", ELEC_POWER),
                    PinSpec("3", "VOUT", rname, ELEC_POWER),
                ),
            )
        )
        soc_pins.append(PinSpec(str(pin_num), rname, rname, ELEC_POWER))
        pin_num += 1

    # CAN0, CAN1 transceivers + connectors (gives 4 CAN edges in catalog: U139<->U40<->J40, U139<->U41<->J41)
    for idx in range(2):
        tx_net = f"CAN{idx}_TX"
        rx_net = f"CAN{idx}_RX"
        ch_net = f"CAN{idx}_H"
        cl_net = f"CAN{idx}_L"
        soc_pins.append(PinSpec(str(pin_num), tx_net, tx_net, ELEC_OUTPUT))
        pin_num += 1
        soc_pins.append(PinSpec(str(pin_num), rx_net, rx_net, ELEC_INPUT))
        pin_num += 1
        parts.append(
            PartSpec(
                refdes=f"U{40 + idx}",
                value="TJA1051",
                model="TJA1051",
                description="CAN 收发器",
                footprint="SOP-8",
                x_mm=110.0,
                y_mm=20.0 + idx * 10.0,
                pins=(
                    PinSpec("1", "VCC", rail_names[2], ELEC_POWER),
                    PinSpec("2", "GND", "GND", ELEC_POWER),
                    PinSpec("3", "TXD", tx_net, ELEC_INPUT),
                    PinSpec("4", "RXD", rx_net, ELEC_OUTPUT),
                    PinSpec("5", "CANH", ch_net, ELEC_BIDIR),
                    PinSpec("6", "CANL", cl_net, ELEC_BIDIR),
                ),
            )
        )
        parts.append(
            PartSpec(
                refdes=f"J{40 + idx}",
                value=f"CAN{idx}_CONN",
                footprint="HDR-TH_3P-P2.54",
                x_mm=125.0,
                y_mm=20.0 + idx * 10.0,
                pins=(
                    PinSpec("1", "CANH", ch_net, ELEC_BIDIR),
                    PinSpec("2", "CANL", cl_net, ELEC_BIDIR),
                    PinSpec("3", "GND", "GND", ELEC_POWER),
                ),
            )
        )

    # UART2 transceiver + header (2 UART edges: U139<->U45 and U139<->J45)
    soc_pins.append(PinSpec(str(pin_num), "UART2_TX", "UART2_TX", ELEC_OUTPUT))
    pin_num += 1
    soc_pins.append(PinSpec(str(pin_num), "UART2_RX", "UART2_RX", ELEC_INPUT))
    pin_num += 1
    soc_pins.append(PinSpec(str(pin_num), "UART2_DBG_TX", "UART2_DBG_TX", ELEC_OUTPUT))
    pin_num += 1
    soc_pins.append(PinSpec(str(pin_num), "UART2_DBG_RX", "UART2_DBG_RX", ELEC_INPUT))
    pin_num += 1
    parts.append(
        PartSpec(
            refdes="U45",
            value="CH340N",
            model="CH340N",
            description="USB 转串口",
            footprint="SOP-8",
            x_mm=110.0,
            y_mm=44.0,
            pins=(
                PinSpec("1", "VCC", rail_names[3], ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "RXD", "UART2_TX", ELEC_INPUT),
                PinSpec("4", "TXD", "UART2_RX", ELEC_OUTPUT),
                PinSpec("5", "UD+", "USB_DBG_D+", ELEC_BIDIR),
                PinSpec("6", "UD-", "USB_DBG_D-", ELEC_BIDIR),
            ),
        )
    )
    parts.append(
        PartSpec(
            refdes="USB1",
            value="USB-C",
            footprint="USB-C-SMD",
            x_mm=125.0,
            y_mm=44.0,
            pins=(
                PinSpec("1", "D+", "USB_DBG_D+", ELEC_BIDIR),
                PinSpec("2", "D-", "USB_DBG_D-", ELEC_BIDIR),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
        )
    )
    parts.append(
        PartSpec(
            refdes="J45",
            value="UART2_HDR",
            footprint="HDR-TH_3P-P2.54",
            x_mm=125.0,
            y_mm=54.0,
            pins=(
                PinSpec("1", "TX", "UART2_DBG_TX", ELEC_BIDIR),
                PinSpec("2", "RX", "UART2_DBG_RX", ELEC_BIDIR),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
        )
    )

    # 72 peripheral connectors/headers to push total nodes > 100 and candidate paths > 128
    for idx in range(72):
        sig_a = f"GPIO_BUS_{idx:02d}_A"
        sig_b = f"GPIO_BUS_{idx:02d}_B"
        soc_pins.append(PinSpec(str(pin_num), sig_a, sig_a, ELEC_BIDIR))
        pin_num += 1
        soc_pins.append(PinSpec(str(pin_num), sig_b, sig_b, ELEC_BIDIR))
        pin_num += 1
        parts.append(
            PartSpec(
                refdes=f"H{idx + 1}",
                value=f"HDR_{idx + 1}",
                footprint="HDR-TH_3P-P2.54",
                x_mm=12.0 + (idx % 12) * 10.0,
                y_mm=78.0 + (idx // 12) * 6.0,
                pins=(
                    PinSpec("1", "VCC", rail_names[idx % len(rail_names)], ELEC_POWER),
                    PinSpec("2", "IOA", sig_a, ELEC_BIDIR),
                    PinSpec("3", "IOB", sig_b, ELEC_BIDIR),
                ),
            )
        )

    # Central SoC U139
    parts.append(
        PartSpec(
            refdes="U139",
            value="SOC_REF_3588",
            model="RK3588",
            description="SoC 微控制器",
            footprint="BGA-624",
            x_mm=soc_x,
            y_mm=soc_y,
            pins=tuple(soc_pins),
        )
    )

    # Radial decoupling rings around U139 for monotonic decap_proximity_mm (0.5, 10, 100)
    parts.append(_p2("C1", "100nF", soc_x + 0.3, soc_y, rail_names[0], "GND", footprint="C0201"))
    parts.append(_p2("C2", "100nF", soc_x + 5.0, soc_y, rail_names[0], "GND", footprint="C0402"))
    parts.append(_p2("C3", "10uF", soc_x + 40.0, soc_y, rail_names[0], "GND", footprint="C0603"))

    b = EpruBuilder()
    _append_schematic_documents(b, sch_uuid="sch_soc", board_id="board_soc", parts=parts)
    _append_pcb_document(
        b,
        pcb_uuid="pcb_soc",
        title="Synthetic_Scaled_SoC",
        board_id="board_soc",
        parts=parts,
        width_mm=140.0,
        height_mm=120.0,
        four_layer=True,
    )
    return _write_epro2_zip(dest, "synthetic_scaled_soc", [("main.epru", b.text().encode("utf-8"))])


# ---------------------------------------------------------------------------
# Archetype 5: Schematic-annotated thermal_catalog + autofill corpus
# ---------------------------------------------------------------------------


def build_thermal_catalog_epro2(dest: Path) -> Path:
    """Synthesize a schematic-annotated ``.epro2`` with empty PCB values and catalog MPNs."""
    parts: list[PartSpec] = [
        PartSpec(
            refdes="J1",
            value="USB-C",
            pcb_value="",
            footprint="USB-C-SMD",
            x_mm=6.0,
            y_mm=15.0,
            pins=(
                PinSpec("1", "VBUS", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U1",
            value="RTL8156BG",
            model="RTL8156BG",
            symbol="RTL8156BG",
            pcb_value="",
            footprint="QFN-40",
            package="QFN-40",
            x_mm=30.0,
            y_mm=15.0,
            pins=(
                PinSpec("1", "VDD33", "+3V3", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "USB_DP", "USB_DP", ELEC_BIDIR),
                PinSpec("4", "USB_DM", "USB_DM", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="U2",
            value="AMS1117-3.3V",
            model="AMS1117-3.3V",
            symbol="AMS1117-3.3V",
            pcb_value="",
            footprint="SOT-89-3",
            package="SOT-89-3",
            x_mm=16.0,
            y_mm=15.0,
            pins=(
                PinSpec("1", "GND", "GND", ELEC_POWER),
                PinSpec("2", "VOUT", "+3V3", ELEC_POWER),
                PinSpec("3", "VIN", "+5V", ELEC_POWER),
            ),
        ),
        PartSpec(
            refdes="U3",
            value="SY8089A1",
            model="SY8089A1AAC",
            symbol="SY8089A1",
            pcb_value="",
            footprint="SOT-23-5",
            package="SOT-23-5",
            x_mm=16.0,
            y_mm=24.0,
            pins=(
                PinSpec("1", "IN", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "LX", "SW_1V8", ELEC_OUTPUT),
                PinSpec("4", "FB", "+1V8", ELEC_INPUT),
            ),
        ),
        _p2("L1", "2.2uH", 22.0, 24.0, "SW_1V8", "+1V8", footprint="IND-SMD_L4020", pcb_value=""),
        PartSpec(
            refdes="U4",
            value="ADS8329",
            model="ADS8329IRSAT",
            symbol="ADS8329",
            pcb_value="",
            footprint="QFN-16",
            package="QFN-16",
            x_mm=42.0,
            y_mm=15.0,
            pins=(
                PinSpec("1", "VA", "+3V3", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "IN+", "ADC_IN", ELEC_INPUT),
            ),
        ),
        _p2("C1", "10uF", 22.0, 15.0, "+3V3", "GND", footprint="C0603", pcb_value=""),
    ]

    b = EpruBuilder()
    _append_schematic_documents(b, sch_uuid="sch_tcat", board_id="board_tcat", parts=parts)
    _append_pcb_document(
        b,
        pcb_uuid="pcb_tcat",
        title="Synthetic_Thermal_Catalog",
        board_id="board_tcat",
        parts=parts,
        width_mm=56.0,
        height_mm=34.0,
        four_layer=True,
        pours=[
            ("GND", 15, (1.0, 1.0, 55.0, 33.0)),
            ("+3V3", 16, (1.0, 1.0, 55.0, 33.0)),
        ],
    )
    return _write_epro2_zip(dest, "synthetic_thermal_catalog", [("main.epru", b.text().encode("utf-8"))])


def build_autofill_corpus_epro2s(base_dir: Path) -> list[Path]:
    """Synthesize 6 diverse schematic-annotated ``.epro2`` boards for multi-board autofill tests."""

    def _dcin(net: str) -> PartSpec:
        return PartSpec(
            "J1",
            "DC-IN",
            4.0,
            15.0,
            (PinSpec("1", "VIN", net, ELEC_POWER), PinSpec("2", "GND", "GND", ELEC_POWER)),
            footprint="DC-IN-SMD",
        )

    def _usbc(net: str = "+5V") -> PartSpec:
        return PartSpec(
            "J1",
            "USB-C",
            4.0,
            15.0,
            (PinSpec("1", "VBUS", net, ELEC_POWER), PinSpec("2", "GND", "GND", ELEC_POWER)),
            footprint="USB-C-SMD",
        )

    def _psw(ref: str, val: str, model: str, vin: str, vout: str, fp: str = "SOT-23-6") -> PartSpec:
        return PartSpec(
            ref,
            val,
            10.0,
            15.0,
            (
                PinSpec("1", "IN", vin, ELEC_POWER),
                PinSpec("2", "OUT", vout, ELEC_POWER),
                PinSpec("3", "GND", "GND", ELEC_POWER),
            ),
            model=model,
            footprint=fp,
        )

    def _buck(
        ref: str,
        val: str,
        model: str,
        x: float,
        y: float,
        vin: str,
        sw: str,
        vout: str,
        fp: str = "SOT-23-5",
        sw_pin: str = "LX",
        fb_pin: str = "FB",
    ) -> PartSpec:
        return PartSpec(
            ref,
            val,
            x,
            y,
            (
                PinSpec("1", "IN", vin, ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", sw_pin, sw, ELEC_OUTPUT),
                PinSpec("4", fb_pin, vout, ELEC_INPUT),
            ),
            model=model,
            footprint=fp,
        )

    def _ldo(
        ref: str,
        val: str,
        model: str,
        x: float,
        y: float,
        vin: str,
        vout: str,
        fp: str = "SOT-223",
    ) -> PartSpec:
        return PartSpec(
            ref,
            val,
            x,
            y,
            (
                PinSpec("1", "GND", "GND", ELEC_POWER),
                PinSpec("2", "VOUT", vout, ELEC_POWER),
                PinSpec("3", "VIN", vin, ELEC_POWER),
            ),
            model=model,
            footprint=fp,
        )

    specs: list[tuple[str, list[PartSpec]]] = [
        (
            "01_eth_buck_adc",
            [
                _dcin("+12V"),
                _psw("U10", "TPS2553", "TPS2553", "+12V", "+12V_SW"),
                _buck("U1", "TPS5430", "TPS5430DDA", 14.0, 20.0, "+12V_SW", "SW_5V", "+5V", "SOIC-8", "PH", "VSENSE"),
                _p2("L1", "10uH", 20.0, 20.0, "SW_5V", "+5V", footprint="IND-SMD_L6045"),
                _buck("U2", "SY8089A1", "SY8089A1AAC", 26.0, 20.0, "+5V", "SW_3V3", "+3V3"),
                _p2("L2", "2.2uH", 32.0, 20.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _ldo("U3", "AMS1117-1.8", "AMS1117-1.8", 26.0, 10.0, "+3V3", "+1V8"),
                _ldo("U6", "AMS1117-3.3", "AMS1117-3.3", 14.0, 10.0, "+5V", "+3V3_AUX"),
                PartSpec(
                    "U4",
                    "RTL8211F",
                    40.0,
                    20.0,
                    (
                        PinSpec("1", "VDD", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDD18", "+1V8", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                        PinSpec("4", "TXD0", "RGMII_TXD0", ELEC_OUTPUT),
                    ),
                    model="RTL8211F-CG",
                    footprint="QFN-40",
                ),
                PartSpec(
                    "U5",
                    "ADS8329",
                    40.0,
                    10.0,
                    (
                        PinSpec("1", "VA", "+3V3_AUX", ELEC_POWER),
                        PinSpec("2", "GND", "GND", ELEC_POWER),
                        PinSpec("3", "IN+", "AIN0", ELEC_INPUT),
                    ),
                    model="ADS8329IRSAT",
                    footprint="QFN-16",
                ),
                _p2("C1", "10uF", 36.0, 20.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
        (
            "02_usb_eth_ldo",
            [
                _usbc("+5V"),
                _psw("U10", "SY6280", "SY6280AAC", "+5V", "+5V_SW", "SOT-23-5"),
                _buck("U1", "SY8089A1", "SY8089A1AAC", 16.0, 20.0, "+5V_SW", "SW_3V3", "+3V3"),
                _p2("L1", "2.2uH", 22.0, 20.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _ldo("U2", "AMS1117-3.3", "AMS1117-3.3V", 16.0, 10.0, "+5V_SW", "+3V3_AUX", "SOT-89-3"),
                _buck("U3", "SY8089A1", "SY8089A1AAC", 26.0, 10.0, "+5V_SW", "SW_1V2", "+1V2"),
                _p2("L2", "2.2uH", 32.0, 10.0, "SW_1V2", "+1V2", footprint="IND-SMD_L4020"),
                PartSpec(
                    "U4",
                    "RTL8156BG",
                    40.0,
                    16.0,
                    (
                        PinSpec("1", "VDD33", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDD12", "+1V2", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                    ),
                    model="RTL8156BG",
                    footprint="QFN-40",
                ),
                _p2("C1", "10uF", 36.0, 20.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
        (
            "03_multi_buck_mcu",
            [
                _dcin("+24V"),
                _psw("U10", "TPS2553", "TPS2553", "+24V", "+24V_SW"),
                _buck("U1", "TPS5430", "TPS5430DDA", 16.0, 22.0, "+24V_SW", "SW_5V", "+5V", "SOIC-8", "PH", "VSENSE"),
                _p2("L1", "10uH", 22.0, 22.0, "SW_5V", "+5V", footprint="IND-SMD_L6045"),
                _buck("U2", "SY8089A1", "SY8089A1AAC", 28.0, 22.0, "+5V", "SW_3V3", "+3V3"),
                _p2("L2", "2.2uH", 34.0, 22.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _ldo("U3", "AMS1117-1.8", "AMS1117-1.8", 28.0, 10.0, "+3V3", "+1V8"),
                PartSpec(
                    "U4",
                    "STM32G431",
                    42.0,
                    18.0,
                    (
                        PinSpec("1", "VDD", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDD18", "+1V8", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                        PinSpec("4", "PA0", "PWM_OUT", ELEC_OUTPUT),
                    ),
                    model="STM32G431CBU6",
                    footprint="UFQFPN-48",
                ),
                PartSpec(
                    "U5",
                    "ADS8329",
                    42.0,
                    8.0,
                    (
                        PinSpec("1", "VA", "+3V3", ELEC_POWER),
                        PinSpec("2", "GND", "GND", ELEC_POWER),
                        PinSpec("3", "IN+", "ISENSE", ELEC_INPUT),
                    ),
                    model="ADS8329IRSAT",
                    footprint="QFN-16",
                ),
                _p2("C1", "10uF", 38.0, 22.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
        (
            "04_display_boost_buck",
            [
                _dcin("+12V"),
                _psw("U10", "TPS2553", "TPS2553", "+12V", "+12V_SW"),
                _buck("U1", "TPS5430", "TPS5430DDA", 16.0, 22.0, "+12V_SW", "SW_5V", "+5V", "SOIC-8", "PH", "VSENSE"),
                _p2("L1", "10uH", 22.0, 22.0, "SW_5V", "+5V", footprint="IND-SMD_L6045"),
                _buck("U2", "SY8089A1", "SY8089A1AAC", 28.0, 22.0, "+5V", "SW_3V3", "+3V3"),
                _p2("L2", "2.2uH", 34.0, 22.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _ldo("U3", "AMS1117-3.3", "AMS1117-3.3", 28.0, 10.0, "+5V", "+3V3_IO"),
                PartSpec(
                    "U4",
                    "RTL8211F",
                    42.0,
                    16.0,
                    (
                        PinSpec("1", "VDD", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDDIO", "+3V3_IO", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                        PinSpec("4", "RXD0", "RGMII_RXD0", ELEC_INPUT),
                    ),
                    model="RTL8211F-CG",
                    footprint="QFN-40",
                ),
                _p2("C1", "10uF", 38.0, 22.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
        (
            "05_sensor_hub_power",
            [
                _usbc("+5V"),
                _psw("U10", "SY6280", "SY6280AAC", "+5V", "+5V_SW", "SOT-23-5"),
                _buck("U1", "SY8089A1", "SY8089A1AAC", 16.0, 22.0, "+5V_SW", "SW_3V3", "+3V3"),
                _p2("L1", "2.2uH", 22.0, 22.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _buck("U2", "SY8089A1", "SY8089A1AAC", 16.0, 10.0, "+5V_SW", "SW_1V8", "+1V8"),
                _p2("L2", "2.2uH", 22.0, 10.0, "SW_1V8", "+1V8", footprint="IND-SMD_L4020"),
                _ldo("U3", "AMS1117-3.3", "AMS1117-3.3", 28.0, 10.0, "+5V_SW", "+3V3_AN"),
                PartSpec(
                    "U4",
                    "ADS8329",
                    40.0,
                    16.0,
                    (
                        PinSpec("1", "VA", "+3V3_AN", ELEC_POWER),
                        PinSpec("2", "GND", "GND", ELEC_POWER),
                        PinSpec("3", "IN+", "SENSOR_IN", ELEC_INPUT),
                    ),
                    model="ADS8329IRSAT",
                    footprint="QFN-16",
                ),
                PartSpec(
                    "U5",
                    "RTL8156BG",
                    40.0,
                    24.0,
                    (
                        PinSpec("1", "VDD33", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDD18", "+1V8", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                    ),
                    model="RTL8156BG",
                    footprint="QFN-40",
                ),
                _p2("C1", "10uF", 34.0, 22.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
        (
            "06_industrial_controller",
            [
                _dcin("+24V"),
                _psw("U10", "TPS2553", "TPS2553", "+24V", "+24V_SW"),
                _buck("U1", "TPS5430", "TPS5430DDA", 16.0, 22.0, "+24V_SW", "SW_5V", "+5V", "SOIC-8", "PH", "VSENSE"),
                _p2("L1", "10uH", 22.0, 22.0, "SW_5V", "+5V", footprint="IND-SMD_L6045"),
                _buck("U2", "SY8089A1", "SY8089A1AAC", 28.0, 22.0, "+5V", "SW_3V3", "+3V3"),
                _p2("L2", "2.2uH", 34.0, 22.0, "SW_3V3", "+3V3", footprint="IND-SMD_L4020"),
                _ldo("U3", "AMS1117-1.8", "AMS1117-1.8", 28.0, 10.0, "+3V3", "+1V8"),
                PartSpec(
                    "U4",
                    "RTL8211F",
                    42.0,
                    20.0,
                    (
                        PinSpec("1", "VDD", "+3V3", ELEC_POWER),
                        PinSpec("2", "VDD18", "+1V8", ELEC_POWER),
                        PinSpec("3", "GND", "GND", ELEC_POWER),
                        PinSpec("4", "TXD0", "RGMII_TXD0", ELEC_OUTPUT),
                    ),
                    model="RTL8211F-CG",
                    footprint="QFN-40",
                ),
                PartSpec(
                    "U5",
                    "ADS8329",
                    42.0,
                    10.0,
                    (
                        PinSpec("1", "VA", "+3V3", ELEC_POWER),
                        PinSpec("2", "GND", "GND", ELEC_POWER),
                        PinSpec("3", "IN+", "AIN1", ELEC_INPUT),
                    ),
                    model="ADS8329IRSAT",
                    footprint="QFN-16",
                ),
                _p2("C1", "10uF", 38.0, 22.0, "+3V3", "GND", footprint="C0603"),
            ],
        ),
    ]

    paths: list[Path] = []
    for name, parts in specs:
        b = EpruBuilder()
        _append_schematic_documents(b, sch_uuid=f"sch_{name}", board_id=f"board_{name}", parts=parts)
        _append_pcb_document(
            b,
            pcb_uuid=f"pcb_{name}",
            title=f"Synthetic_{name}",
            board_id=f"board_{name}",
            parts=parts,
            width_mm=54.0,
            height_mm=32.0,
            four_layer=True,
            pours=[
                ("GND", 15, (1.0, 1.0, 53.0, 31.0)),
                ("+3V3", 16, (1.0, 1.0, 53.0, 31.0)),
            ],
        )
        out = _write_epro2_zip(
            base_dir / f"{name}.epro2",
            f"synthetic_{name}",
            [("main.epru", b.text().encode("utf-8"))],
        )
        paths.append(out)
    return paths


# ---------------------------------------------------------------------------
# Archetype 6: Routed and Unrouted .epro2 board pair (ratlines)
# ---------------------------------------------------------------------------


def build_routed_unrouted_pair(base_dir: Path) -> tuple[Path, Path]:
    """Synthesize a routed and unrouted ``.epro2`` pair with identical pads and nets."""
    parts: list[PartSpec] = [
        PartSpec(
            refdes="J1",
            value="USB-C",
            footprint="USB-C-SMD",
            x_mm=8.0,
            y_mm=16.0,
            pad_pitch_mm=1.6,
            pins=(
                PinSpec("1", "VBUS", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "DP", "USB_DP", ELEC_BIDIR),
                PinSpec("4", "DM", "USB_DM", ELEC_BIDIR),
            ),
        ),
        PartSpec(
            refdes="U1",
            value="MCU_REF",
            footprint="QFP-8",
            x_mm=26.0,
            y_mm=16.0,
            pad_pitch_mm=1.6,
            pins=(
                PinSpec("1", "VCC", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "DP", "USB_DP", ELEC_BIDIR),
                PinSpec("4", "DM", "USB_DM", ELEC_BIDIR),
                PinSpec("5", "TX", "UART_TX", ELEC_OUTPUT),
                PinSpec("6", "RX", "UART_RX", ELEC_INPUT),
            ),
        ),
        PartSpec(
            refdes="H1",
            value="HDR-4P",
            footprint="HDR-4P",
            x_mm=44.0,
            y_mm=16.0,
            pad_pitch_mm=1.6,
            pins=(
                PinSpec("1", "VCC", "+5V", ELEC_POWER),
                PinSpec("2", "GND", "GND", ELEC_POWER),
                PinSpec("3", "TX", "UART_TX", ELEC_BIDIR),
                PinSpec("4", "RX", "UART_RX", ELEC_BIDIR),
            ),
        ),
        _p2("C1", "100nF", 18.0, 26.0, "+5V", "GND", footprint="C0603", pad_pitch_mm=1.6),
        _p2("C2", "100nF", 34.0, 26.0, "+5V", "GND", footprint="C0603", pad_pitch_mm=1.6),
    ]

    # Compute pad positions deterministically so routed traces connect every multi-pad net.
    def _build_one(routed: bool) -> bytes:
        b = EpruBuilder()
        # First compute pad coordinates using the same layout rule
        net_pads: dict[str, list[tuple[float, float]]] = {}
        for part in parts:
            offsets = _pad_offsets_for_pins(part.pins, pitch_mm=part.pad_pitch_mm)
            for pin in part.pins:
                if pin.net:
                    ox, oy = offsets[pin.num]
                    net_pads.setdefault(pin.net, []).append(
                        (round(part.x_mm + ox, 4), round(part.y_mm + oy, 4))
                    )
        traces: list[tuple[str, int, float, float, float, float, float]] = []
        if routed:
            for net, pts in sorted(net_pads.items()):
                for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
                    traces.append((net, 1, x0, y0, x1, y1, 0.25))
        _append_pcb_document(
            b,
            pcb_uuid="pcb_routed" if routed else "pcb_unrouted",
            title="Synthetic_Routed" if routed else "Synthetic_Unrouted",
            board_id="board_pair",
            parts=parts,
            width_mm=56.0,
            height_mm=34.0,
            traces=traces or None,
        )
        return b.text().encode("utf-8")

    routed_path = _write_epro2_zip(
        base_dir / "synthetic_pair_routed.epro2",
        "synthetic_pair_routed",
        [("main.epru", _build_one(True))],
    )
    unrouted_path = _write_epro2_zip(
        base_dir / "synthetic_pair_unrouted.epro2",
        "synthetic_pair_unrouted",
        [("main.epru", _build_one(False))],
    )
    return routed_path, unrouted_path


# ---------------------------------------------------------------------------
# Archetype 7: Synthetic eval manifest (impedance scan + MCP probe corpus)
# ---------------------------------------------------------------------------


def build_synthetic_eval_manifest(base_dir: Path) -> Path:
    """Synthesize a temporary eval manifest with high-speed diff pairs and probe boards."""
    base_dir.mkdir(parents=True, exist_ok=True)

    def _build_hs_board(
        filename: str,
        *,
        diff_pairs: list[tuple[str, str]],
        slow_nets: list[str],
        netless_pad_count: int = 0,
    ) -> tuple[Path, list[dict[str, Any]], list[dict[str, Any]]]:
        parts: list[PartSpec] = []
        all_nets = [n for pair in diff_pairs for n in pair] + list(slow_nets)
        if netless_pad_count:
            # Mostly netless pads to verify netless-board reporting
            netless_pins = tuple(
                PinSpec(str(i + 1), f"P{i + 1}", "", ELEC_PASSIVE) for i in range(netless_pad_count)
            )
            parts.append(
                PartSpec(
                    refdes="U1",
                    value="NETLESS_IC",
                    footprint="QFP-NETLESS",
                    x_mm=25.0,
                    y_mm=20.0,
                    pad_pitch_mm=0.8,
                    pins=netless_pins,
                )
            )
            parts.append(_p2("R1", "10k", 10.0, 10.0, "GND", "+3V3", footprint="R0603"))
            b = EpruBuilder()
            netless_traces = [
                ("", 1, 10.0, 15.0 + i * 1.0, 45.0, 15.0 + i * 1.0, 0.20) for i in range(18)
            ]
            _append_pcb_document(
                b,
                pcb_uuid=f"pcb_{filename}",
                title=filename,
                board_id=f"board_{filename}",
                parts=parts,
                width_mm=60.0,
                height_mm=40.0,
                four_layer=True,
                traces=netless_traces,
                pours=[("GND", 15, (1.0, 1.0, 59.0, 39.0))],
            )
            return (
                _write_epro2_zip(base_dir / f"{filename}.epro2", filename, [("main.epru", b.text().encode("utf-8"))]),
                [],
                [],
            )

        u1_pins = [PinSpec("1", "VCC", "+3V3", ELEC_POWER), PinSpec("2", "GND", "GND", ELEC_POWER)]
        j1_pins = [PinSpec("1", "VCC", "+3V3", ELEC_POWER), PinSpec("2", "GND", "GND", ELEC_POWER)]
        for idx, net in enumerate(all_nets, start=3):
            u1_pins.append(PinSpec(str(idx), net, net, ELEC_BIDIR))
            j1_pins.append(PinSpec(str(idx), net, net, ELEC_BIDIR))

        parts.extend(
            [
                PartSpec(
                    refdes="U1",
                    value="HS_SOC",
                    model="HS_SOC",
                    footprint="QFP-HS",
                    x_mm=18.0,
                    y_mm=24.0,
                    pad_pitch_mm=1.2,
                    pins=tuple(u1_pins),
                    page="01_Core",
                ),
                PartSpec(
                    refdes="J1",
                    value="HS_CONN",
                    model="HS_CONN",
                    footprint="HDR-HS",
                    x_mm=54.0,
                    y_mm=24.0,
                    pad_pitch_mm=1.2,
                    pins=tuple(j1_pins),
                    page="02_IO",
                ),
            ]
        )

        # Compute exact pad locations and route clean parallel traces + GND reference plane
        u1_off = _pad_offsets_for_pins(tuple(u1_pins), pitch_mm=1.2)
        j1_off = _pad_offsets_for_pins(tuple(j1_pins), pitch_mm=1.2)
        traces: list[tuple[str, int, float, float, float, float, float]] = []
        vias: list[tuple[str, float, float, float, float]] = []

        # Route +3V3 as a wide power rail on Top Layer (used for DC & route probes)
        p_u1_vcc = (18.0 + u1_off["1"][0], 24.0 + u1_off["1"][1])
        p_j1_vcc = (54.0 + j1_off["1"][0], 24.0 + j1_off["1"][1])
        mid_y = 38.0
        traces.append(("+3V3", 1, p_u1_vcc[0], p_u1_vcc[1], p_u1_vcc[0], mid_y, 1.0))
        traces.append(("+3V3", 1, p_u1_vcc[0], mid_y, p_j1_vcc[0], mid_y, 1.0))
        traces.append(("+3V3", 1, p_j1_vcc[0], mid_y, p_j1_vcc[0], p_j1_vcc[1], 1.0))

        # Route GND with a via drop to Inner1 plane
        p_u1_gnd = (18.0 + u1_off["2"][0], 24.0 + u1_off["2"][1])
        p_j1_gnd = (54.0 + j1_off["2"][0], 24.0 + j1_off["2"][1])
        traces.append(("GND", 1, p_u1_gnd[0], p_u1_gnd[1], p_u1_gnd[0], 8.0, 0.8))
        traces.append(("GND", 1, p_u1_gnd[0], 8.0, p_j1_gnd[0], 8.0, 0.8))
        traces.append(("GND", 1, p_j1_gnd[0], 8.0, p_j1_gnd[0], p_j1_gnd[1], 0.8))
        vias.append(("GND", p_u1_gnd[0], 8.0, 0.30, 0.60))
        vias.append(("GND", p_j1_gnd[0], 8.0, 0.30, 0.60))

        # Route coupled differential pairs closely spaced on Top Layer over Inner1 GND plane
        pair_y = 34.0
        for p_idx, (pos_net, neg_net) in enumerate(diff_pairs):
            pos_pin = str(3 + p_idx * 2)
            neg_pin = str(4 + p_idx * 2)
            u_pos = (18.0 + u1_off[pos_pin][0], 24.0 + u1_off[pos_pin][1])
            j_pos = (54.0 + j1_off[pos_pin][0], 24.0 + j1_off[pos_pin][1])
            u_neg = (18.0 + u1_off[neg_pin][0], 24.0 + u1_off[neg_pin][1])
            j_neg = (54.0 + j1_off[neg_pin][0], 24.0 + j1_off[neg_pin][1])
            y_pos = pair_y - p_idx * 2.0
            y_neg = y_pos - 0.35
            traces.append((pos_net, 1, u_pos[0], u_pos[1], 26.0, y_pos, 0.15))
            traces.append((pos_net, 1, 26.0, y_pos, 46.0, y_pos, 0.15))
            traces.append((pos_net, 1, 46.0, y_pos, j_pos[0], j_pos[1], 0.15))
            traces.append((neg_net, 1, u_neg[0], u_neg[1], 26.0, y_neg, 0.15))
            traces.append((neg_net, 1, 26.0, y_neg, 46.0, y_neg, 0.15))
            traces.append((neg_net, 1, 46.0, y_neg, j_neg[0], j_neg[1], 0.15))

        # Route slow nets
        for s_idx, s_net in enumerate(slow_nets):
            spin = str(3 + len(diff_pairs) * 2 + s_idx)
            u_s = (18.0 + u1_off[spin][0], 24.0 + u1_off[spin][1])
            j_s = (54.0 + j1_off[spin][0], 24.0 + j1_off[spin][1])
            sy = 12.0 + s_idx * 1.0
            traces.append((s_net, 1, u_s[0], u_s[1], 30.0, sy, 0.20))
            traces.append((s_net, 1, 30.0, sy, j_s[0], j_s[1], 0.20))

        b = EpruBuilder()
        _append_schematic_documents(b, sch_uuid=f"sch_{filename}", board_id=f"board_{filename}", parts=parts)
        _append_pcb_document(
            b,
            pcb_uuid=f"pcb_{filename}",
            title=filename,
            board_id=f"board_{filename}",
            parts=parts,
            width_mm=72.0,
            height_mm=46.0,
            four_layer=True,
            traces=traces,
            vias=vias,
            pours=[("GND", 15, (1.0, 1.0, 71.0, 45.0))],
        )
        out = _write_epro2_zip(
            base_dir / f"{filename}.epro2",
            filename,
            [("main.epru", b.text().encode("utf-8"))],
        )
        route_probes = [{"pcb_index": 1, "pairs": [{"from_pad": "U1.1", "to_pad": "J1.1"}]}]
        dc_probes = [
            {
                "pcb_index": 1,
                "pairs": [{"from_pad": "U1.1", "to_pad": "J1.1"}],
                "current_a": 0.5,
                "dx_mm": 0.5,
                "check_dx_mm": 0.25,
            }
        ]
        return out, dc_probes, route_probes

    c03_path, _, _ = _build_hs_board(
        "C03_netless",
        diff_pairs=[],
        slow_nets=[],
        netless_pad_count=20,
    )
    c04_path, c04_dc, c04_rt = _build_hs_board(
        "C04_eth_diff",
        diff_pairs=[("AP_0", "AN_0"), ("MDIP0_PHY0", "MDIN0_PHY0")],
        slow_nets=["I2C_SCL", "I2C_SDA", "LED_STATUS", "P0_L_G"],
    )
    a01_path, a01_dc, a01_rt = _build_hs_board(
        "A01_hdmi_soc",
        diff_pairs=[("HDMI0_TX0P_PORT", "HDMI0_TX0N_PORT"), ("USB_D+", "USB_D-")],
        slow_nets=["HDMI_CEC", "HDMI_HPDIN", "I2C1_SCL"],
    )
    a02_path, a02_dc, a02_rt = _build_hs_board(
        "A02_mipi_hdmi",
        diff_pairs=[
            ("HDMI_TX0P", "HDMI_TX0N"),
            ("MIPI_DPHY_DSI_TX_CLKP", "MIPI_DPHY_DSI_TX_CLKN"),
        ],
        slow_nets=["LED_PWR", "I2C0_SDA"],
    )

    manifest = {
        "license": "Apache-2.0",
        "tiers": {
            "C": [
                {"id": "C03", "file": c03_path.name, "dc_probes": [], "route_probes": []},
                {"id": "C04", "file": c04_path.name, "dc_probes": c04_dc, "route_probes": c04_rt},
            ],
            "A": [
                {"id": "A01", "file": a01_path.name, "dc_probes": a01_dc, "route_probes": a01_rt},
                {"id": "A02", "file": a02_path.name, "dc_probes": a02_dc, "route_probes": a02_rt},
            ],
        },
    }
    manifest_path = base_dir / "synthetic_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path
