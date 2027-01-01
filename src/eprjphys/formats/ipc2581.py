"""Pure-Python, XXE-safe IPC-2581 (`.xml`, `.cvg`) format parser.

Parses IPC-2581 Rev A/B/C XML documents into normalized right-handed Y-up
millimeter records using only the Python standard library.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from eprjphys.core.arc_geometry import tessellate_arc_mm
from eprjphys.core.units import MIL_TO_MM
from eprjphys.core.zip_guard import MAX_ZIP_TOTAL_BYTES

Point2D = tuple[float, float]

IPC2581_SUFFIXES: frozenset[str] = frozenset({".xml", ".cvg"})
MAX_IPC2581_BYTES: int = MAX_ZIP_TOTAL_BYTES

_UNIT_SCALE_TO_MM: dict[str, float] = {
    "MILLIMETER": 1.0,
    "MM": 1.0,
    "INCH": 25.4,
    "IN": 25.4,
    "MICRON": 1.0e-3,
    "UM": 1.0e-3,
    "MIL": MIL_TO_MM,
}

_FORBIDDEN_XML_DECL_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_IPC2581_SNIFF_RE = re.compile(rb"<\s*(?:[A-Za-z_][\w.-]*:)?IPC-2581\b")


@dataclass(frozen=True, slots=True)
class Ipc2581Primitive:
    kind: str  # "circle" | "rect" | "oval" | "polygon"
    width_mm: float = 0.0
    height_mm: float = 0.0
    polygon_mm: tuple[Point2D, ...] = ()


@dataclass(frozen=True, slots=True)
class Ipc2581LayerDef:
    name: str
    function: str  # CONDUCTOR | SIGNAL | PLANE | MIXED | DIELCORE | DIELPREG | SOLDERMASK | SILKSCREEN | DRILL | ...
    side: str = "ALL"  # TOP | BOTTOM | INTERNAL | ALL
    polarity: str = "POSITIVE"


@dataclass(frozen=True, slots=True)
class Ipc2581StackupEntry:
    name: str
    thickness_mm: float | None = None
    material: str = ""
    permittivity: float | None = None
    loss_tangent: float | None = None
    sequence: int | None = None


@dataclass(frozen=True, slots=True)
class Ipc2581Trace:
    net: str
    layer: str
    start_mm: Point2D
    end_mm: Point2D
    width_mm: float
    is_arc: bool = False
    arc_mid_mm: Point2D | None = None
    arc_length_mm: float | None = None


@dataclass(frozen=True, slots=True)
class Ipc2581Polygon:
    net: str
    layer: str
    exterior_mm: tuple[Point2D, ...]
    holes_mm: tuple[tuple[Point2D, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class Ipc2581Via:
    net: str
    x_mm: float
    y_mm: float
    drill_mm: float
    pad_mm: float
    start_layer: str
    end_layer: str
    plated: bool = True


@dataclass(frozen=True, slots=True)
class Ipc2581Pad:
    refdes: str
    pin: str
    net: str
    layer: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    drill_mm: float = 0.0
    plated: bool = True
    polygon_mm: tuple[Point2D, ...] = ()


@dataclass(frozen=True, slots=True)
class Ipc2581Component:
    refdes: str
    layer: str
    x_mm: float
    y_mm: float
    angle_deg: float = 0.0
    package_ref: str = ""
    part: str = ""
    value: str = ""


@dataclass(slots=True)
class Ipc2581Document:
    name: str
    units: str = "MILLIMETER"
    revision: str = ""
    layers: dict[str, Ipc2581LayerDef] = field(default_factory=dict)
    stackup: list[Ipc2581StackupEntry] = field(default_factory=list)
    outline_mm: tuple[Point2D, ...] = ()
    cutouts_mm: list[tuple[Point2D, ...]] = field(default_factory=list)
    nets: set[str] = field(default_factory=set)
    traces: list[Ipc2581Trace] = field(default_factory=list)
    polygons: list[Ipc2581Polygon] = field(default_factory=list)
    vias: list[Ipc2581Via] = field(default_factory=list)
    pads: list[Ipc2581Pad] = field(default_factory=list)
    components: list[Ipc2581Component] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _attr_float(elem: ET.Element, *names: str, default: float | None = None) -> float | None:
    for name in names:
        raw = elem.attrib.get(name)
        if raw is not None and raw.strip():
            try:
                val = float(raw)
                if math.isfinite(val):
                    return val
            except ValueError:
                continue
    return default


def _attr_str(elem: ET.Element, *names: str, default: str = "") -> str:
    for name in names:
        raw = elem.attrib.get(name)
        if raw is not None and raw.strip():
            return raw.strip()
    return default


def _find_child(elem: ET.Element, tag_name: str) -> ET.Element | None:
    for child in elem:
        if _local(child.tag) == tag_name:
            return child
    return None


def _iter_children(elem: ET.Element, tag_name: str) -> list[ET.Element]:
    return [child for child in elem if _local(child.tag) == tag_name]


def _check_xml_safety(raw: bytes, source_label: str) -> None:
    if len(raw) > MAX_IPC2581_BYTES:
        raise ValueError(
            f"IPC-2581 file {source_label!r} exceeds maximum size cap ({MAX_IPC2581_BYTES} bytes)."
        )
    if _FORBIDDEN_XML_DECL_RE.search(raw):
        raise ValueError(
            f"IPC-2581 XML security guard: forbidden DOCTYPE or ENTITY declaration in {source_label!r}."
        )


def is_ipc2581_file(path: Path | str) -> bool:
    """Return True if *path* is an `.xml` or `.cvg` file whose root is `<IPC-2581>`."""
    target = Path(path)
    if not target.is_file() or target.suffix.lower() not in IPC2581_SUFFIXES:
        return False
    try:
        with target.open("rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return bool(_IPC2581_SNIFF_RE.search(head))


def _close_ring(pts: list[Point2D]) -> tuple[Point2D, ...]:
    if len(pts) < 3:
        return ()
    cleaned: list[Point2D] = [pts[0]]
    for pt in pts[1:]:
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1.0e-7:
            cleaned.append(pt)
    if len(cleaned) < 3:
        return ()
    if math.hypot(cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]) > 1.0e-7:
        cleaned.append(cleaned[0])
    return tuple(cleaned) if len(cleaned) >= 4 else ()


def _tessellate_curve_step(
    start: Point2D,
    end: Point2D,
    center: Point2D,
    clockwise: bool,
) -> list[Point2D]:
    r1 = math.hypot(start[0] - center[0], start[1] - center[1])
    if r1 < 1.0e-9:
        return [end]
    a1 = math.atan2(start[1] - center[1], start[0] - center[0])
    a2 = math.atan2(end[1] - center[1], end[0] - center[0])
    if clockwise:
        delta = a2 - a1
        if delta >= 0.0:
            delta -= 2.0 * math.pi
    else:
        delta = a2 - a1
        if delta <= 0.0:
            delta += 2.0 * math.pi
    sweep_deg = math.degrees(delta)
    if abs(sweep_deg) < 1.0e-4:
        return [end]
    pts = tessellate_arc_mm(start, end, sweep_deg)
    return list(pts[1:]) if len(pts) > 1 else [end]


def _parse_polygon_elem(elem: ET.Element, scale: float) -> tuple[Point2D, ...]:
    pts: list[Point2D] = []
    for child in elem:
        tag = _local(child.tag)
        if tag in {"PolyBegin", "PolyStepSegment"}:
            x = _attr_float(child, "x")
            y = _attr_float(child, "y")
            if x is not None and y is not None:
                pts.append((x * scale, y * scale))
        elif tag == "PolyStepCurve":
            x = _attr_float(child, "x")
            y = _attr_float(child, "y")
            cx = _attr_float(child, "centerX")
            cy = _attr_float(child, "centerY")
            cw = _attr_str(child, "clockwise", default="false").lower() in {"true", "1", "yes"}
            if x is not None and y is not None:
                end_pt = (x * scale, y * scale)
                if pts and cx is not None and cy is not None:
                    pts.extend(_tessellate_curve_step(pts[-1], end_pt, (cx * scale, cy * scale), cw))
                else:
                    pts.append(end_pt)
    return _close_ring(pts)


def _parse_primitive_elem(elem: ET.Element, scale: float) -> Ipc2581Primitive | None:
    tag = _local(elem.tag)
    if tag == "Circle":
        diam = _attr_float(elem, "diameter", default=0.0) or 0.0
        d_mm = abs(diam) * scale
        return Ipc2581Primitive(kind="circle", width_mm=d_mm, height_mm=d_mm)
    if tag == "RectCenter":
        w = (_attr_float(elem, "width", default=0.0) or 0.0) * scale
        h = (_attr_float(elem, "height", default=0.0) or 0.0) * scale
        return Ipc2581Primitive(kind="rect", width_mm=abs(w), height_mm=abs(h))
    if tag == "RectRound":
        w = (_attr_float(elem, "width", default=0.0) or 0.0) * scale
        h = (_attr_float(elem, "height", default=0.0) or 0.0) * scale
        return Ipc2581Primitive(kind="rect", width_mm=abs(w), height_mm=abs(h))
    if tag == "Oval":
        w = (_attr_float(elem, "width", default=0.0) or 0.0) * scale
        h = (_attr_float(elem, "height", default=0.0) or 0.0) * scale
        return Ipc2581Primitive(kind="oval", width_mm=abs(w), height_mm=abs(h))
    if tag in {"Contour", "Polygon"}:
        poly_el = _find_child(elem, "Polygon") if tag == "Contour" else elem
        if poly_el is not None:
            ring = _parse_polygon_elem(poly_el, scale)
            if ring:
                xs = [p[0] for p in ring]
                ys = [p[1] for p in ring]
                return Ipc2581Primitive(
                    kind="polygon",
                    width_mm=max(xs) - min(xs),
                    height_mm=max(ys) - min(ys),
                    polygon_mm=ring,
                )
    return None


def _rotate_and_translate(
    pt: Point2D,
    angle_deg: float,
    ox: float,
    oy: float,
    mirror: bool = False,
) -> Point2D:
    x, y = (-pt[0] if mirror else pt[0]), pt[1]
    if abs(angle_deg) > 1.0e-9:
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
        x, y = x * c - y * s, x * s + y * c
    return (x + ox, y + oy)


def _resolve_line_width(
    elem: ET.Element,
    line_dict: dict[str, float],
    scale: float,
) -> float:
    ref = _find_child(elem, "LineDescRef")
    if ref is not None:
        ref_id = _attr_str(ref, "id")
        if ref_id in line_dict:
            return line_dict[ref_id]
    desc = _find_child(elem, "LineDesc")
    if desc is not None:
        w = _attr_float(desc, "lineWidth")
        if w is not None and w > 0:
            return w * scale
    return 0.2


def _resolve_primitive(
    elem: ET.Element,
    prim_dict: dict[str, Ipc2581Primitive],
    scale: float,
) -> Ipc2581Primitive | None:
    ref = _find_child(elem, "StandardPrimitiveRef")
    if ref is not None:
        ref_id = _attr_str(ref, "id")
        if ref_id in prim_dict:
            return prim_dict[ref_id]
    for child in elem:
        prim = _parse_primitive_elem(child, scale)
        if prim is not None:
            return prim
    return None


def parse_ipc2581_bytes(raw: bytes, *, name: str = "board") -> Ipc2581Document:
    """Parse IPC-2581 XML bytes into an :class:`Ipc2581Document`."""
    _check_xml_safety(raw, name)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed IPC-2581 XML in {name!r}: {exc}") from exc

    if _local(root.tag) != "IPC-2581":
        raise ValueError(f"Expected root element <IPC-2581> in {name!r}, got <{_local(root.tag)}>.")

    doc = Ipc2581Document(name=name, revision=_attr_str(root, "revision"))

    # Determine units from CadHeader (defaults to MILLIMETER per IPC-2581).
    ecad = _find_child(root, "Ecad")
    cad_header = _find_child(ecad, "CadHeader") if ecad is not None else None
    units_raw = _attr_str(cad_header, "units", default="MILLIMETER").upper() if cad_header is not None else "MILLIMETER"
    scale = _UNIT_SCALE_TO_MM.get(units_raw)
    if scale is None:
        doc.warnings.append(f"Unknown IPC-2581 CadHeader units={units_raw!r}; defaulting to MILLIMETER.")
        scale = 1.0
        units_raw = "MILLIMETER"
    doc.units = units_raw

    # Parse Content dictionaries (StandardPrimitive, LineDesc).
    prim_dict: dict[str, Ipc2581Primitive] = {}
    line_dict: dict[str, float] = {}
    content = _find_child(root, "Content")
    if content is not None:
        dict_std = _find_child(content, "DictionaryStandard")
        if dict_std is not None:
            dict_units = _attr_str(dict_std, "units", default=units_raw).upper()
            dict_scale = _UNIT_SCALE_TO_MM.get(dict_units, scale)
            for entry in _iter_children(dict_std, "EntryStandard"):
                eid = _attr_str(entry, "id")
                if not eid:
                    continue
                for sub in entry:
                    prim = _parse_primitive_elem(sub, dict_scale)
                    if prim is not None:
                        prim_dict[eid] = prim
                        break
        dict_line = _find_child(content, "DictionaryLineDesc")
        if dict_line is not None:
            dict_units = _attr_str(dict_line, "units", default=units_raw).upper()
            dict_scale = _UNIT_SCALE_TO_MM.get(dict_units, scale)
            for entry in _iter_children(dict_line, "EntryLineDesc"):
                eid = _attr_str(entry, "id")
                ld = _find_child(entry, "LineDesc")
                if eid and ld is not None:
                    w = _attr_float(ld, "lineWidth")
                    if w is not None and w > 0:
                        line_dict[eid] = w * dict_scale

    if ecad is None:
        doc.warnings.append("IPC-2581 file has no <Ecad> section.")
        return doc
    cad_data = _find_child(ecad, "CadData")
    if cad_data is None:
        doc.warnings.append("IPC-2581 <Ecad> has no <CadData> section.")
        return doc

    # 1. Layers
    for layer_el in _iter_children(cad_data, "Layer"):
        lname = _attr_str(layer_el, "name")
        if not lname:
            continue
        doc.layers[lname] = Ipc2581LayerDef(
            name=lname,
            function=_attr_str(layer_el, "layerFunction", default="SIGNAL").upper(),
            side=_attr_str(layer_el, "side", default="ALL").upper(),
            polarity=_attr_str(layer_el, "polarity", default="POSITIVE").upper(),
        )

    # 2. Stackup
    for stackup_el in _iter_children(cad_data, "Stackup"):
        groups = _iter_children(stackup_el, "StackupGroup")
        containers = groups if groups else [stackup_el]
        for grp in containers:
            for sl in _iter_children(grp, "StackupLayer"):
                ref = _attr_str(sl, "layerOrGroupRef", "name")
                if not ref:
                    continue
                thick = _attr_float(sl, "thickness")
                thick_mm = thick * scale if thick is not None and thick > 0 else None
                er = _attr_float(sl, "dielConst", "dielectricConstant")
                df = _attr_float(sl, "lossTangent")
                seq_f = _attr_float(sl, "sequence")
                doc.stackup.append(
                    Ipc2581StackupEntry(
                        name=ref,
                        thickness_mm=thick_mm,
                        material=_attr_str(sl, "matDes", "material"),
                        permittivity=er,
                        loss_tangent=df,
                        sequence=int(seq_f) if seq_f is not None else None,
                    )
                )

    # 3. Step (use primary Step)
    steps = _iter_children(cad_data, "Step")
    if not steps:
        doc.warnings.append("IPC-2581 <CadData> has no <Step> element.")
        return doc
    step = steps[0]
    step_name = _attr_str(step, "name")
    if step_name and doc.name == "board":
        doc.name = step_name

    # 3a. Profile (board outline & cutouts)
    profile = _find_child(step, "Profile")
    if profile is not None:
        poly_el = _find_child(profile, "Polygon")
        if poly_el is not None:
            doc.outline_mm = _parse_polygon_elem(poly_el, scale)
        for cut_el in _iter_children(profile, "Cutout"):
            ring = _parse_polygon_elem(cut_el, scale)
            if ring:
                doc.cutouts_mm.append(ring)

    # 3b. LogicalNet & PhyNetGroup -> pin-to-net mapping
    pin_to_net: dict[tuple[str, str], str] = {}
    for lnet in _iter_children(step, "LogicalNet"):
        net_name = _attr_str(lnet, "name")
        if not net_name:
            continue
        doc.nets.add(net_name)
        for pin_ref in _iter_children(lnet, "PinRef"):
            comp_ref = _attr_str(pin_ref, "componentRef")
            pin_num = _attr_str(pin_ref, "pin")
            if comp_ref and pin_num:
                pin_to_net[(comp_ref, pin_num)] = net_name

    for png in _iter_children(step, "PhyNetGroup"):
        for pnet in _iter_children(png, "PhyNet"):
            net_name = _attr_str(pnet, "name")
            if net_name:
                doc.nets.add(net_name)

    # 3c. Packages (for pin locations when Component doesn't emit LayerFeature pads)
    packages: dict[str, list[tuple[str, Point2D, Ipc2581Primitive | None]]] = {}
    for pkg in _iter_children(step, "Package"):
        pkg_name = _attr_str(pkg, "name")
        if not pkg_name:
            continue
        pkg_pins: list[tuple[str, Point2D, Ipc2581Primitive | None]] = []
        for pin_el in _iter_children(pkg, "Pin"):
            pnum = _attr_str(pin_el, "number", "name")
            loc = _find_child(pin_el, "Location")
            px = (_attr_float(loc, "x", default=0.0) or 0.0) * scale if loc is not None else 0.0
            py = (_attr_float(loc, "y", default=0.0) or 0.0) * scale if loc is not None else 0.0
            prim = _resolve_primitive(pin_el, prim_dict, scale)
            if pnum:
                pkg_pins.append((pnum, (px, py), prim))
        packages[pkg_name] = pkg_pins

    # 3d. Components
    comp_by_ref: dict[str, Ipc2581Component] = {}
    for comp_el in _iter_children(step, "Component"):
        refdes = _attr_str(comp_el, "refDes")
        if not refdes:
            continue
        layer_ref = _attr_str(comp_el, "layerRef")
        loc = _find_child(comp_el, "Location")
        cx = (_attr_float(loc, "x", default=0.0) or 0.0) * scale if loc is not None else 0.0
        cy = (_attr_float(loc, "y", default=0.0) or 0.0) * scale if loc is not None else 0.0
        xform = _find_child(comp_el, "Xform")
        rot = _attr_float(xform, "rotation", default=0.0) or 0.0 if xform is not None else 0.0
        comp = Ipc2581Component(
            refdes=refdes,
            layer=layer_ref,
            x_mm=cx,
            y_mm=cy,
            angle_deg=rot,
            package_ref=_attr_str(comp_el, "packageRef"),
            part=_attr_str(comp_el, "part"),
            value=_attr_str(comp_el, "value", "part"),
        )
        doc.components.append(comp)
        comp_by_ref[refdes] = comp

    # 3e. PadStacks (vias & through-hole pads)
    for ps in _iter_children(step, "PadStack"):
        ps_net = _attr_str(ps, "net")
        if ps_net:
            doc.nets.add(ps_net)
        holes = _iter_children(ps, "LayerHole")
        layer_pads = _iter_children(ps, "LayerPad")
        drill_mm = 0.0
        hole_x, hole_y = 0.0, 0.0
        plated = True
        if holes:
            h0 = holes[0]
            drill_mm = abs(_attr_float(h0, "diameter", default=0.0) or 0.0) * scale
            hole_x = (_attr_float(h0, "x", default=0.0) or 0.0) * scale
            hole_y = (_attr_float(h0, "y", default=0.0) or 0.0) * scale
            plating_status = _attr_str(h0, "platingStatus", default="PLATED").upper()
            plated = plating_status != "NONPLATED"

        pad_layers: list[str] = []
        max_pad_mm = drill_mm
        is_via = False
        for lp in layer_pads:
            lref = _attr_str(lp, "layerRef")
            pad_use = _attr_str(lp, "padUse", default="REGULAR").upper()
            if pad_use == "VIA" or not _find_child(lp, "PinRef"):
                is_via = True
            if lref:
                pad_layers.append(lref)
            prim = _resolve_primitive(lp, prim_dict, scale)
            if prim is not None:
                max_pad_mm = max(max_pad_mm, prim.width_mm, prim.height_mm)

        if drill_mm > 0 and is_via and pad_layers:
            doc.vias.append(
                Ipc2581Via(
                    net=ps_net,
                    x_mm=hole_x,
                    y_mm=hole_y,
                    drill_mm=drill_mm,
                    pad_mm=max(max_pad_mm, drill_mm),
                    start_layer=pad_layers[0],
                    end_layer=pad_layers[-1],
                    plated=plated,
                )
            )

    # 3f. LayerFeature (traces, arcs, polygons, pads, drill vias)
    seen_pin_pads: set[tuple[str, str, str]] = set()
    for lf in _iter_children(step, "LayerFeature"):
        layer_ref = _attr_str(lf, "layerRef")
        if not layer_ref:
            continue
        layer_def = doc.layers.get(layer_ref)
        is_drill_layer = layer_def is not None and layer_def.function in {"DRILL", "ROUT"}

        for set_el in _iter_children(lf, "Set"):
            set_net = _attr_str(set_el, "net")
            if set_net:
                doc.nets.add(set_net)
            pad_usage = _attr_str(set_el, "padUsage", default="").upper()

            # Hole elements inside Set (common in drill layers)
            for hole_el in _iter_children(set_el, "Hole"):
                h_diam = abs(_attr_float(hole_el, "diameter", default=0.0) or 0.0) * scale
                hx = (_attr_float(hole_el, "x", default=0.0) or 0.0) * scale
                hy = (_attr_float(hole_el, "y", default=0.0) or 0.0) * scale
                h_plated = _attr_str(hole_el, "platingStatus", default="PLATED").upper() != "NONPLATED"
                if h_diam > 0:
                    doc.vias.append(
                        Ipc2581Via(
                            net=set_net,
                            x_mm=hx,
                            y_mm=hy,
                            drill_mm=h_diam,
                            pad_mm=h_diam * 1.6,
                            start_layer="",
                            end_layer="",
                            plated=h_plated,
                        )
                    )

            # Pad elements directly under Set
            for pad_el in _iter_children(set_el, "Pad"):
                _ingest_pad_element(
                    pad_el,
                    layer_ref=layer_ref,
                    set_net=set_net,
                    pad_usage=pad_usage,
                    is_drill_layer=is_drill_layer,
                    prim_dict=prim_dict,
                    pin_to_net=pin_to_net,
                    scale=scale,
                    doc=doc,
                    seen_pin_pads=seen_pin_pads,
                )

            # Features containers
            for feat_box in _iter_children(set_el, "Features"):
                for feat in feat_box:
                    ftag = _local(feat.tag)
                    if ftag == "Line":
                        sx = _attr_float(feat, "startX")
                        sy = _attr_float(feat, "startY")
                        ex = _attr_float(feat, "endX")
                        ey = _attr_float(feat, "endY")
                        if sx is None or sy is None or ex is None or ey is None:
                            continue
                        width_mm = _resolve_line_width(feat, line_dict, scale)
                        doc.traces.append(
                            Ipc2581Trace(
                                net=set_net,
                                layer=layer_ref,
                                start_mm=(sx * scale, sy * scale),
                                end_mm=(ex * scale, ey * scale),
                                width_mm=width_mm,
                            )
                        )
                    elif ftag == "Arc":
                        sx = _attr_float(feat, "startX")
                        sy = _attr_float(feat, "startY")
                        ex = _attr_float(feat, "endX")
                        ey = _attr_float(feat, "endY")
                        cx = _attr_float(feat, "centerX")
                        cy = _attr_float(feat, "centerY")
                        if None in (sx, sy, ex, ey, cx, cy):
                            continue
                        cw = _attr_str(feat, "clockwise", default="false").lower() in {"true", "1", "yes"}
                        width_mm = _resolve_line_width(feat, line_dict, scale)
                        p1 = (float(sx) * scale, float(sy) * scale)
                        p2 = (float(ex) * scale, float(ey) * scale)
                        c_pt = (float(cx) * scale, float(cy) * scale)
                        arc_pts = [p1, *_tessellate_curve_step(p1, p2, c_pt, cw)]
                        for a_pt, b_pt in zip(arc_pts, arc_pts[1:], strict=False):
                            if math.hypot(b_pt[0] - a_pt[0], b_pt[1] - a_pt[1]) > 1.0e-7:
                                doc.traces.append(
                                    Ipc2581Trace(
                                        net=set_net,
                                        layer=layer_ref,
                                        start_mm=a_pt,
                                        end_mm=b_pt,
                                        width_mm=width_mm,
                                        is_arc=True,
                                    )
                                )
                    elif ftag == "Contour":
                        poly_el = _find_child(feat, "Polygon")
                        if poly_el is None:
                            continue
                        ext = _parse_polygon_elem(poly_el, scale)
                        if not ext:
                            continue
                        holes_list: list[tuple[Point2D, ...]] = []
                        for cut_el in _iter_children(feat, "Cutout"):
                            h_ring = _parse_polygon_elem(cut_el, scale)
                            if h_ring:
                                holes_list.append(h_ring)
                        doc.polygons.append(
                            Ipc2581Polygon(
                                net=set_net,
                                layer=layer_ref,
                                exterior_mm=ext,
                                holes_mm=tuple(holes_list),
                            )
                        )
                    elif ftag == "Polygon":
                        ext = _parse_polygon_elem(feat, scale)
                        if ext:
                            doc.polygons.append(
                                Ipc2581Polygon(net=set_net, layer=layer_ref, exterior_mm=ext)
                            )
                    elif ftag == "Pad":
                        _ingest_pad_element(
                            feat,
                            layer_ref=layer_ref,
                            set_net=set_net,
                            pad_usage=pad_usage,
                            is_drill_layer=is_drill_layer,
                            prim_dict=prim_dict,
                            pin_to_net=pin_to_net,
                            scale=scale,
                            doc=doc,
                            seen_pin_pads=seen_pin_pads,
                        )

    # 3g. Synthesize pads from Package + Component + LogicalNet if not already emitted in LayerFeature
    for comp in doc.components:
        pkg_pins = packages.get(comp.package_ref, ())
        if not pkg_pins:
            continue
        for pnum, local_pt, prim in pkg_pins:
            key = (comp.refdes, pnum, comp.layer)
            if key in seen_pin_pads:
                continue
            bx, by = _rotate_and_translate(local_pt, comp.angle_deg, comp.x_mm, comp.y_mm)
            net_name = pin_to_net.get((comp.refdes, pnum), "")
            w_mm = prim.width_mm if prim and prim.width_mm > 0 else 0.8
            h_mm = prim.height_mm if prim and prim.height_mm > 0 else 0.8
            doc.pads.append(
                Ipc2581Pad(
                    refdes=comp.refdes,
                    pin=pnum,
                    net=net_name,
                    layer=comp.layer,
                    x_mm=bx,
                    y_mm=by,
                    width_mm=w_mm,
                    height_mm=h_mm,
                )
            )
            seen_pin_pads.add(key)

    return doc


def _ingest_pad_element(
    pad_el: ET.Element,
    *,
    layer_ref: str,
    set_net: str,
    pad_usage: str,
    is_drill_layer: bool,
    prim_dict: dict[str, Ipc2581Primitive],
    pin_to_net: dict[tuple[str, str], str],
    scale: float,
    doc: Ipc2581Document,
    seen_pin_pads: set[tuple[str, str, str]],
) -> None:
    loc = _find_child(pad_el, "Location")
    px = (_attr_float(loc, "x", default=0.0) or 0.0) * scale if loc is not None else 0.0
    py = (_attr_float(loc, "y", default=0.0) or 0.0) * scale if loc is not None else 0.0
    prim = _resolve_primitive(pad_el, prim_dict, scale)
    w_mm = prim.width_mm if prim and prim.width_mm > 0 else 0.8
    h_mm = prim.height_mm if prim and prim.height_mm > 0 else 0.8
    pin_ref = _find_child(pad_el, "PinRef")
    comp_ref = _attr_str(pin_ref, "componentRef") if pin_ref is not None else ""
    pin_num = _attr_str(pin_ref, "pin") if pin_ref is not None else ""
    net_name = set_net or (pin_to_net.get((comp_ref, pin_num), "") if comp_ref and pin_num else "")

    if is_drill_layer or pad_usage == "VIA":
        diam = max(w_mm, h_mm)
        doc.vias.append(
            Ipc2581Via(
                net=net_name,
                x_mm=px,
                y_mm=py,
                drill_mm=diam * 0.5 if not is_drill_layer else diam,
                pad_mm=diam,
                start_layer="",
                end_layer="",
                plated=True,
            )
        )
        return

    poly_mm: tuple[Point2D, ...] = ()
    if prim and prim.polygon_mm:
        poly_mm = tuple((pt[0] + px, pt[1] + py) for pt in prim.polygon_mm)
    doc.pads.append(
        Ipc2581Pad(
            refdes=comp_ref,
            pin=pin_num,
            net=net_name,
            layer=layer_ref,
            x_mm=px,
            y_mm=py,
            width_mm=w_mm,
            height_mm=h_mm,
            polygon_mm=poly_mm,
        )
    )
    if comp_ref and pin_num:
        seen_pin_pads.add((comp_ref, pin_num, layer_ref))


def parse_ipc2581(path: Path | str) -> Ipc2581Document:
    """Read and parse an IPC-2581 `.xml` or `.cvg` file from disk."""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"IPC-2581 file does not exist: {target}")
    size = target.stat().st_size
    if size > MAX_IPC2581_BYTES:
        raise ValueError(
            f"IPC-2581 file {target.name!r} declares {size} bytes (size cap {MAX_IPC2581_BYTES} bytes)."
        )
    raw = target.read_bytes()
    return parse_ipc2581_bytes(raw, name=target.stem)


__all__ = [
    "IPC2581_SUFFIXES",
    "MAX_IPC2581_BYTES",
    "Ipc2581Component",
    "Ipc2581Document",
    "Ipc2581LayerDef",
    "Ipc2581Pad",
    "Ipc2581Polygon",
    "Ipc2581Primitive",
    "Ipc2581StackupEntry",
    "Ipc2581Trace",
    "Ipc2581Via",
    "is_ipc2581_file",
    "parse_ipc2581",
    "parse_ipc2581_bytes",
]
