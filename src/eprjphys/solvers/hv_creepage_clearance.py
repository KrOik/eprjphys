"""High-voltage PCB clearance and creepage safety screening (IPC-2221B / IEC 60664-1).

Computes exact Euclidean air clearance via Shapely nearest points, milled-slot surface
detour creepage across PCB cutouts, IEC 60664-1 altitude multiplication factors, and
board-level net-pair spacing checks. Strictly marked ``screen_only`` (pre-compliance
engineering screening; does not replace notified-body safety certification).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Any, Literal

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, unary_union

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

ConductorClass = Literal[
    "internal",
    "external_uncoated",
    "external_coated",
    "external_leads_uncoated",
]
PollutionDegree = Literal[1, 2, 3]
MaterialGroup = Literal["I", "II", "IIIa", "IIIb"]
InsulationType = Literal["functional", "basic", "supplementary", "reinforced"]

# IPC-2221B Table 6-1 (mm) up to 500 V peak, plus per-volt linear factor above 500 V.
_IPC2221B_ROWS: tuple[tuple[float, dict[str, float]], ...] = (
    (15.0, {"internal": 0.05, "external_uncoated": 0.10, "external_coated": 0.05,
            "external_leads_uncoated": 0.13}),
    (30.0, {"internal": 0.05, "external_uncoated": 0.10, "external_coated": 0.05,
            "external_leads_uncoated": 0.13}),
    (50.0, {"internal": 0.10, "external_uncoated": 0.60, "external_coated": 0.13,
            "external_leads_uncoated": 0.13}),
    (100.0, {"internal": 0.10, "external_uncoated": 0.60, "external_coated": 0.13,
             "external_leads_uncoated": 0.13}),
    (150.0, {"internal": 0.20, "external_uncoated": 0.60, "external_coated": 0.40,
             "external_leads_uncoated": 0.40}),
    (170.0, {"internal": 0.20, "external_uncoated": 1.25, "external_coated": 0.40,
             "external_leads_uncoated": 0.40}),
    (250.0, {"internal": 0.20, "external_uncoated": 1.25, "external_coated": 0.40,
             "external_leads_uncoated": 0.40}),
    (300.0, {"internal": 0.20, "external_uncoated": 1.25, "external_coated": 0.40,
             "external_leads_uncoated": 0.80}),
    (500.0, {"internal": 0.25, "external_uncoated": 2.50, "external_coated": 0.80,
             "external_leads_uncoated": 0.80}),
)
_IPC2221B_ABOVE_500_PER_V: dict[str, float] = {
    "internal": 0.0025,
    "external_uncoated": 0.0050,
    "external_coated": 0.00305,
    "external_leads_uncoated": 0.00305,
}

# IEC 60664-1 Table A.2 clearance altitude correction breakpoints (m -> multiplier).
_ALTITUDE_TABLE: tuple[tuple[float, float], ...] = (
    (0.0, 1.00),
    (2000.0, 1.00),
    (3000.0, 1.14),
    (4000.0, 1.29),
    (5000.0, 1.48),
)

# IEC 60664-1 Table F.4 basic creepage distance (mm) vs RMS working voltage (V).
# Indexed by (pollution_degree, material_group). Group IIIb capped at 630 V in standard.
_IEC_V_RMS: tuple[float, ...] = (
    10.0, 25.0, 50.0, 100.0, 125.0, 160.0, 200.0, 250.0, 320.0, 400.0, 500.0, 630.0, 800.0, 1000.0
)
_IEC_CREEPAGE_BASIC: dict[tuple[int, str], tuple[float, ...]] = {
    (1, "I"): (0.08, 0.09, 0.11, 0.14, 0.16, 0.18, 0.20, 0.22, 0.25, 0.32, 0.4, 0.5, 0.63, 0.8),
    (1, "II"): (0.08, 0.09, 0.11, 0.14, 0.16, 0.18, 0.20, 0.22, 0.25, 0.32, 0.4, 0.5, 0.63, 0.8),
    (1, "IIIa"): (0.08, 0.09, 0.11, 0.14, 0.16, 0.18, 0.2, 0.22, 0.25, 0.32, 0.4, 0.5, 0.63, 0.8),
    (1, "IIIb"): (0.08, 0.09, 0.11, 0.14, 0.16, 0.18, 0.2, 0.22, 0.25, 0.32, 0.4, 0.5, 0.63, 0.8),
    (2, "I"): (0.4, 0.42, 0.6, 0.7, 0.75, 0.8, 1.0, 1.25, 1.6, 2.0, 2.5, 3.2, 4.0, 5.0),
    (2, "II"): (0.4, 0.42, 0.85, 1.0, 1.05, 1.1, 1.4, 1.8, 2.2, 2.8, 3.6, 4.5, 5.6, 7.1),
    (2, "IIIa"): (0.4, 0.42, 1.2, 1.4, 1.5, 1.6, 2.0, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0),
    (2, "IIIb"): (0.4, 0.42, 1.2, 1.4, 1.5, 1.6, 2.0, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0),
    (3, "I"): (1.0, 1.25, 1.5, 1.8, 1.9, 2.0, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0, 12.5),
    (3, "II"): (1.0, 1.25, 1.7, 2.0, 2.1, 2.2, 2.8, 3.6, 4.5, 5.6, 7.1, 9.0, 11.2, 14.0),
    (3, "IIIa"): (1.0, 1.25, 1.9, 2.2, 2.4, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0, 12.5, 16.0),
    (3, "IIIb"): (1.0, 1.25, 1.9, 2.2, 2.4, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0, 10.0, 12.5, 16.0),
}


def ipc2221b_min_spacing_mm(
    peak_voltage_v: float,
    *,
    conductor_class: ConductorClass = "external_coated",
) -> float:
    """Return IPC-2221B Table 6-1 minimum conductor spacing (mm) for peak voltage."""
    if conductor_class not in _IPC2221B_ABOVE_500_PER_V:
        raise ValueError(f"Unsupported conductor_class: {conductor_class!r}")
    v = float(peak_voltage_v)
    if not (math.isfinite(v) and v >= 0.0):
        raise ValueError("peak_voltage_v must be finite and >= 0")
    if v == 0.0:
        return 0.0
    for limit_v, row in _IPC2221B_ROWS:
        if v <= limit_v:
            return float(row[conductor_class])
    base_500 = _IPC2221B_ROWS[-1][1][conductor_class]
    return float(base_500 + (v - 500.0) * _IPC2221B_ABOVE_500_PER_V[conductor_class])


def iec60664_altitude_factor(altitude_m: float) -> float:
    """Return IEC 60664-1 Table A.2 clearance altitude correction multiplier."""
    alt = float(altitude_m)
    if not (math.isfinite(alt) and 0.0 <= alt <= 5000.0):
        raise ValueError("altitude_m must be finite and in [0, 5000] m")
    for (a0, f0), (a1, f1) in zip(_ALTITUDE_TABLE[:-1], _ALTITUDE_TABLE[1:], strict=True):
        if alt <= a1:
            t = (alt - a0) / max(a1 - a0, 1.0e-12)
            return float(f0 + t * (f1 - f0))
    return float(_ALTITUDE_TABLE[-1][1])


def iec60664_min_creepage_mm(
    rms_voltage_v: float,
    *,
    pollution_degree: PollutionDegree = 2,
    material_group: MaterialGroup = "IIIa",
    insulation: InsulationType = "basic",
) -> float:
    """Return IEC 60664-1 Table F.4 minimum creepage distance (mm) vs RMS working voltage."""
    key = (int(pollution_degree), str(material_group))
    if key not in _IEC_CREEPAGE_BASIC:
        raise ValueError(
            f"Unsupported (pollution_degree={pollution_degree}, material_group={material_group})"
        )
    if insulation not in ("functional", "basic", "supplementary", "reinforced"):
        raise ValueError(f"Unsupported insulation type: {insulation!r}")
    v = float(rms_voltage_v)
    if not (math.isfinite(v) and v >= 0.0):
        raise ValueError("rms_voltage_v must be finite and >= 0")
    if v == 0.0:
        return 0.0

    vals = _IEC_CREEPAGE_BASIC[key]
    if v <= _IEC_V_RMS[0]:
        base = vals[0]
    elif v >= _IEC_V_RMS[-1]:
        base = vals[-1] * (v / _IEC_V_RMS[-1])
    else:
        base = vals[-1]
        for (v0, d0), (v1, d1) in zip(
            zip(_IEC_V_RMS[:-1], vals[:-1], strict=True),
            zip(_IEC_V_RMS[1:], vals[1:], strict=True),
            strict=True,
        ):
            if v <= v1:
                t = (v - v0) / (v1 - v0)
                base = d0 + t * (d1 - d0)
                break
    factor = 2.0 if insulation == "reinforced" else 1.0
    return float(base * factor)


def _as_polygon(obj: Any) -> Polygon | None:
    if isinstance(obj, Polygon):
        return obj if (not obj.is_empty and obj.area > 0.0) else None
    if isinstance(obj, (tuple, list)) and len(obj) >= 3:
        try:
            poly = Polygon(obj)
            return poly if (not poly.is_empty and poly.area > 0.0) else None
        except Exception:
            return None
    return None


def _slot_detour_distance(
    pt_a: Point, pt_b: Point, slot: Polygon
) -> float:
    """Compute shortest perimeter-hugging surface detour around a single blocking slot."""
    boundary = slot.boundary
    if boundary.is_empty:
        return float(pt_a.distance(pt_b))
    ep_a = nearest_points(pt_a, boundary)[1]
    ep_b = nearest_points(pt_b, boundary)[1]
    s_a = boundary.project(ep_a)
    s_b = boundary.project(ep_b)
    perim = boundary.length
    d_along = abs(s_b - s_a)
    short_arc = min(d_along, perim - d_along)
    return float(pt_a.distance(ep_a) + short_arc + pt_b.distance(ep_b))


def measure_pair_clearance_and_creepage(
    geom_a: Any,
    geom_b: Any,
    *,
    cutouts_mm: Sequence[Any] = (),
    min_slot_width_mm: float = 1.0,
) -> dict[str, Any]:
    """Measure Euclidean air clearance and slot-aware creepage between two 2D geometries."""
    validate_positive_finite(min_slot_width_mm, "min_slot_width_mm")
    pt_a, pt_b = nearest_points(geom_a, geom_b)
    clearance = float(pt_a.distance(pt_b))
    creepage = clearance
    slot_extended = False

    if clearance > 0.0 and cutouts_mm:
        seg = LineString([pt_a, pt_b])
        for raw_slot in cutouts_mm:
            slot = _as_polygon(raw_slot)
            if slot is None:
                continue
            minx, miny, maxx, maxy = slot.bounds
            if min(maxx - minx, maxy - miny) < min_slot_width_mm:
                continue
            if seg.crosses(slot) and not (slot.contains(pt_a) or slot.contains(pt_b)):
                detour = _slot_detour_distance(pt_a, pt_b, slot)
                if detour > creepage + 1.0e-9:
                    creepage = detour
                    slot_extended = True

    return {
        "clearance_mm": clearance,
        "creepage_mm": creepage,
        "slot_extended_creepage": slot_extended,
        "point_a_mm": [float(pt_a.x), float(pt_a.y)],
        "point_b_mm": [float(pt_b.x), float(pt_b.y)],
    }


def _collect_net_layer_geometries(
    board: Any, target_nets: set[str]
) -> dict[tuple[str, str], Any]:
    """Build per-(net, layer) Shapely copper unions from traces, pads, vias, and polygons."""
    shapes: dict[tuple[str, str], list[Any]] = {}

    for tr in getattr(board, "traces", ()) or ():
        net = str(getattr(tr, "net", "") or "")
        if net not in target_nets:
            continue
        layer = str(getattr(tr, "layer", "") or "")
        w = float(getattr(tr, "width_mm", 0.0) or 0.0)
        if not layer or w <= 0.0:
            continue
        ls = LineString([tr.start_mm, tr.end_mm])
        shapes.setdefault((net, layer), []).append(ls.buffer(0.5 * w, cap_style=1))

    for pad in getattr(board, "pads", ()) or ():
        net = str(getattr(pad, "net", "") or "")
        if net not in target_nets:
            continue
        layer = str(getattr(pad, "layer", "") or "")
        if not layer:
            continue
        w = max(float(getattr(pad, "width_mm", 0.0) or 0.0), 0.05)
        h = max(float(getattr(pad, "height_mm", 0.0) or 0.0), 0.05)
        x = float(pad.x_mm)
        y = float(pad.y_mm)
        shapes.setdefault((net, layer), []).append(
            Polygon(
                [
                    (x - 0.5 * w, y - 0.5 * h),
                    (x + 0.5 * w, y - 0.5 * h),
                    (x + 0.5 * w, y + 0.5 * h),
                    (x - 0.5 * w, y + 0.5 * h),
                ]
            )
        )

    for poly_rec in getattr(board, "polygons", ()) or ():
        net = str(getattr(poly_rec, "net", "") or "")
        if net not in target_nets:
            continue
        layer = str(getattr(poly_rec, "layer", "") or "")
        ext = getattr(poly_rec, "exterior_mm", None)
        if not layer or not ext or len(ext) < 3:
            continue
        holes = list(getattr(poly_rec, "holes_mm", ()) or ())
        try:
            pg = Polygon(ext, holes)
            if not pg.is_empty and pg.area > 0.0:
                shapes.setdefault((net, layer), []).append(pg)
        except Exception:
            continue

    copper_layers = [
        str(getattr(lay, "name", ""))
        for lay in (getattr(board, "stackup", ()) or ())
        if str(getattr(lay, "kind", "")).lower() == "copper"
    ]
    for via in getattr(board, "vias", ()) or ():
        net = str(getattr(via, "net", "") or "")
        if net not in target_nets:
            continue
        r = max(0.5 * float(getattr(via, "pad_mm", 0.0) or 0.0), 0.05)
        circ = Point(float(via.x_mm), float(via.y_mm)).buffer(r)
        for lay in copper_layers:
            shapes.setdefault((net, lay), []).append(circ)

    return {key: unary_union(vals) for key, vals in shapes.items() if vals}


def board_hv_spacing_audit(
    board: Any,
    net_voltages_v: Mapping[str, float],
    *,
    standard: Literal["ipc2221b", "iec60664"] = "iec60664",
    conductor_class: ConductorClass = "external_coated",
    pollution_degree: PollutionDegree = 2,
    material_group: MaterialGroup = "IIIa",
    insulation: InsulationType = "basic",
    altitude_m: float = 2000.0,
    min_slot_width_mm: float = 1.0,
) -> dict[str, Any]:
    """Audit net-pair air clearance and slot-aware creepage across shared PCB layers."""
    if len(net_voltages_v) < 2:
        raise ValueError("net_voltages_v must contain at least 2 nets")
    if standard not in ("ipc2221b", "iec60664"):
        raise ValueError("standard must be 'ipc2221b' or 'iec60664'")
    alt_factor = iec60664_altitude_factor(altitude_m)

    geoms = _collect_net_layer_geometries(board, set(net_voltages_v.keys()))
    layers = sorted({lay for _, lay in geoms})
    outline = getattr(board, "outline", None)
    cutouts = tuple(getattr(outline, "cutouts_mm", ()) or ()) if outline is not None else ()

    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    worst_margin = float("inf")

    for layer in layers:
        present_nets = sorted(net for net, lay in geoms if lay == layer)
        for net_a, net_b in combinations(present_nets, 2):
            dv = abs(float(net_voltages_v[net_a]) - float(net_voltages_v[net_b]))
            if dv <= 0.0:
                continue
            meas = measure_pair_clearance_and_creepage(
                geoms[(net_a, layer)],
                geoms[(net_b, layer)],
                cutouts_mm=cutouts,
                min_slot_width_mm=min_slot_width_mm,
            )
            if standard == "ipc2221b":
                req_clr = ipc2221b_min_spacing_mm(dv, conductor_class=conductor_class) * alt_factor
                req_crp = req_clr
            else:
                req_crp = iec60664_min_creepage_mm(
                    dv,
                    pollution_degree=pollution_degree,
                    material_group=material_group,
                    insulation=insulation,
                )
                # First-order clearance floor (altitude-adjusted).
                req_clr = ipc2221b_min_spacing_mm(
                    dv * math.sqrt(2.0), conductor_class="external_uncoated"
                ) * alt_factor

            clr_margin = meas["clearance_mm"] - req_clr
            crp_margin = meas["creepage_mm"] - req_crp
            pair_margin = min(clr_margin, crp_margin)
            worst_margin = min(worst_margin, pair_margin)
            passed_pair = pair_margin >= 0.0

            row = {
                "layer": layer,
                "net_a": net_a,
                "net_b": net_b,
                "delta_v": dv,
                "clearance_mm": meas["clearance_mm"],
                "required_clearance_mm": req_clr,
                "creepage_mm": meas["creepage_mm"],
                "required_creepage_mm": req_crp,
                "slot_extended_creepage": meas["slot_extended_creepage"],
                "min_margin_mm": pair_margin,
                "passed": passed_pair,
                "point_a_mm": meas["point_a_mm"],
                "point_b_mm": meas["point_b_mm"],
            }
            checks.append(row)
            if not passed_pair:
                violations.append(row)

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=f"{standard.upper()}_Clearance_and_SlotAware_Creepage_Screening",
        material_basis="user_override",
        validity_bounds=(
            f"standard={standard}, altitude_m={altitude_m} (factor={alt_factor:.3f})",
            f"pollution_degree={pollution_degree}, material_group={material_group}, "
            f"insulation={insulation}",
            "Pre-compliance geometric screening only; does not replace safety certification",
        ),
        failure_conditions=(
            "Conformal coating defects, solder mask scratches, or 3D vertical cutouts",
            "Overvoltage category impulse surges exceeding working RMS voltage",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "board_name": str(getattr(board, "name", "")),
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "standard": standard,
        "altitude_factor": alt_factor,
        "passed": len(violations) == 0,
        "check_count": len(checks),
        "violation_count": len(violations),
        "worst_margin_mm": (None if not checks else float(worst_margin)),
        "checks": checks,
        "violations": violations,
        "provenance": provenance,
    }


__all__ = [
    "board_hv_spacing_audit",
    "iec60664_altitude_factor",
    "iec60664_min_creepage_mm",
    "ipc2221b_min_spacing_mm",
    "measure_pair_clearance_and_creepage",
]
