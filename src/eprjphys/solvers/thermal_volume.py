"""Bounded cell-centred steady 3D thermal conduction for coupons and multilayer via-aware ROIs."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

import numpy as np
import shapely
from scipy.interpolate import RegularGridInterpolator
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.linalg import cg, splu, spsolve

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import mm_to_m
from eprjphys.core.watermark import build_payload, seal_structured_dict

from .multiphysics_core import (
    CU_RHO_CP_20C,
    FR4_RHO_CP,
    SOLDER_MASK_K,
    ConservationAudit,
    PhysicsProvenance,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
    evaluate_refinement_series,
    fr4_properties,
    validate_positive_finite,
    validate_temperature_c,
)
from .progressive_hooks import check_solver_cancelled
from .thermal_25d import (
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    board_thermal_domain,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    extract_board_thermal_vias,
    linearized_radiation_h,
    solve_thermal_25d,
    solve_transient_thermal_25d,
)
from .via_check import via_barrel_area_m2


@dataclass(frozen=True)
class Slab:
    thickness_mm: float
    k_xy_w_mk: float
    k_z_w_mk: float


@dataclass(frozen=True)
class SurfaceCooling:
    ambient_c: float
    top_h_w_m2k: float
    bottom_h_w_m2k: float
    bottom_isothermal: bool = False


def _number(value, lo, hi, label):
    if type(value) not in (float, int) or not lo <= value <= hi:
        raise ValueError(f"Invalid {label}: expected {lo}..{hi}")


def _grid(bounds, layers, source, power, cooling, n):
    if type(n) is not int or n not in (1, 2, 3, 4):
        raise ValueError("Refinement must be 1..4")
    if not isinstance(layers, tuple) or not 1 <= len(layers) <= 6:
        raise ValueError("Expected one to six slabs")
    for slab in layers:
        if not isinstance(slab, Slab):
            raise ValueError("Expected Slab")
        _number(slab.thickness_mm, 0.001, 10, "thickness mm")
        for k in (slab.k_xy_w_mk, slab.k_z_w_mk):
            _number(k, 0.01, 2000, "conductivity W/(m K)")
    _number(power, 1e-9, 1000, "power W")
    if not isinstance(cooling, SurfaceCooling) or type(cooling.bottom_isothermal) is not bool:
        raise ValueError("Expected explicit cooling")
    _number(cooling.ambient_c, -100, 300, "ambient °C")
    for h in (cooling.top_h_w_m2k, cooling.bottom_h_w_m2k):
        _number(h, 0, 1e6, "film W/(m² K)")
    if cooling.bottom_isothermal and cooling.bottom_h_w_m2k:
        raise ValueError("Cannot combine fixed temperature and film on bottom")
    if not cooling.bottom_isothermal and not (cooling.top_h_w_m2k or cooling.bottom_h_w_m2k):
        raise ValueError("Insulated domain has no steady heat sink")
    if not isinstance(bounds, tuple) or len(bounds) != 4:
        raise ValueError("Expected x0,y0,x1,y1 in mm")
    for v in bounds:
        _number(v, -1e5, 1e5, "coordinate mm")
    x0, y0, x1, y1 = bounds
    for span in (x1 - x0, y1 - y0):
        _number(span, 0.05, 100, "span mm")
    if (
        not isinstance(source, (shapely.Polygon, shapely.MultiPolygon))
        or not source.is_valid
        or source.area < 1e-8
        or not shapely.box(*bounds).covers(source)
    ):
        raise ValueError("Need a nonempty top heat footprint fully inside coupon")
    count = 6 * n
    # Each physical layer gets at least two cells. Thicker cores get twice as many.
    repeats = np.array([(4 if s.thickness_mm >= 0.2 else 2) * n for s in layers])
    if repeats.sum() * count**2 > 20000:
        raise ValueError("Volume mesh exceeds 20000 cells")
    edges_x = np.linspace(x0, x1, count + 1)
    edges_y = np.linspace(y0, y1, count + 1)
    cells = shapely.box(
        edges_x[None, :-1], edges_y[:-1, None], edges_x[None, 1:], edges_y[1:, None]
    )
    areas = shapely.area(shapely.intersection(cells, source))
    if not math.isclose(float(areas.sum()), source.area, rel_tol=1e-8):
        raise ValueError("Heat footprint area mismatch")
    return edges_x, edges_y, repeats, areas / areas.sum()


def solve_coupon(
    *,
    bounds_mm: tuple,
    layers: tuple[Slab, ...],
    source_mm,
    power_w: float,
    cooling: SurfaceCooling,
    refinement: int,
    fields: bool = False,
):
    """Prescribed uniform top flux on a Shapely polygon. Lateral cuts are insulated."""
    grid = _grid(bounds_mm, layers, source_mm, power_w, cooling, refinement)
    row = _volume(grid, layers, power_w, cooling, fields)
    audit = ConservationAudit(
        checked=True,
        passed=True,
        energy_rel_error=float(row["energy_rel"]),
        max_interior_residual=float(row["residual_l1_rel"]),
        tolerance=1e-6,
        notes=(f"cut_rel={row['cut_rel']:.3e}",),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Anisotropic_Steady_FVM_Coupon",
        material_basis="user_override",
        validity_bounds=(
            "Steady-state linear orthotropic conduction on rectangular coupon",
            "Adiabatic lateral cut planes",
            "Prescribed uniform top-surface heat flux",
        ),
        failure_conditions=(
            "Transient thermal behavior",
            "Temperature-dependent conductivity or surface radiation",
            "Non-rectangular or via-penetrated domains (use board_roi_thermal_3d)",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()
    return dict(
        row,
        refinement=refinement,
        bounds_mm=list(bounds_mm),
        layers=[asdict(s) for s in layers],
        cooling=asdict(cooling),
        source_area_mm2=float(source_mm.area),
        provenance=provenance,
    )


def _volume(grid, layers, power, cooling, fields, fill=None, k_cu=None, *, series_xy=False):
    if type(fields) is not bool:
        raise ValueError("fields must be boolean")
    check_solver_cancelled()
    ex, ey, repeats, weights = grid
    dx, dy = (ex[1] - ex[0]) * 1e-3, (ey[1] - ey[0]) * 1e-3
    area = dx * dy
    layer_id = np.repeat(np.arange(len(layers)), repeats)
    dz = np.repeat(np.array([s.thickness_mm * 1e-3 for s in layers]) / repeats, repeats)[
        :, None, None
    ]
    shape = (len(layer_id), *weights.shape)
    ids = np.arange(math.prod(shape)).reshape(shape)

    def conductivity(attr):
        k = np.array([getattr(s, attr) for s in layers], float)[:, None, None]
        if fill is not None:
            # In a partly filled foil voxel the same area fraction admits
            # different unresolved copper patterns. The optional series mixture
            # affects only in-plane transport, not vertical column conduction.
            if series_xy and attr == "k_xy_w_mk":
                k = 1 / ((1 - fill) / k + fill / k_cu)
            else:
                k = k + (k_cu - k) * fill
        return np.broadcast_to(k[layer_id], shape)

    xy = conductivity("k_xy_w_mk")
    kz = conductivity("k_z_w_mk")
    # Half-cell resistances (K/W). Each internal face is shared exactly once.
    half = (dz / (2 * area * kz), dy / (2 * dx * dz * xy), dx / (2 * dy * dz * xy))
    edges = []
    for axis, res in enumerate(half):
        nodes, half_r = np.moveaxis(ids, axis, 0), np.moveaxis(res, axis, 0)
        g = 1 / (half_r[:-1] + half_r[1:])
        edges.append((nodes[:-1].ravel(), nodes[1:].ravel(), g.ravel()))
    a, b, g = (np.concatenate(items) for items in zip(*edges, strict=True))
    matrix = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=(ids.size, ids.size)
    ).tocsr()
    # Eliminate the heated surface node. Its imposed watts split between the
    # outward film and the first half cell. Solve for rise to avoid ambient offsets.
    top = area * cooling.top_h_w_m2k
    bottom = area * cooling.bottom_h_w_m2k
    rt, rb = half[0][0], half[0][-1]
    gt = top / (1 + top * rt)
    gb = 1 / rb if cooling.bottom_isothermal else bottom / (1 + bottom * rb)
    diagonal = matrix.diagonal().reshape(shape)
    diagonal[0] += gt
    diagonal[-1] += gb
    matrix.setdiag(diagonal.ravel())
    q = weights * power
    rhs = np.zeros(shape)
    rhs[0] = q / (1 + top * rt)
    check_solver_cancelled()
    t = spsolve(matrix, rhs.ravel(), permc_spec="MMD_AT_PLUS_A").reshape(shape)
    check_solver_cancelled()
    if not np.isfinite(t).all() or t.min() < -1e-7:
        raise ArithmeticError("Invalid steady temperature")
    top_rise = (t[0] + q * rt) / (1 + top * rt)
    bottom_rise = np.zeros_like(q) if cooling.bottom_isothermal else t[-1] / (1 + bottom * rb)
    out_top = top * top_rise
    out_bottom = gb * t[-1]
    net = power - out_top.sum()
    flux = []
    balance = np.zeros(shape)
    balance[0] += q - out_top
    balance[-1] -= out_bottom
    for axis, (i, j, conductance) in enumerate(edges):
        flow = (t.ravel()[i] - t.ravel()[j]) * conductance
        balance.ravel()[i] -= flow
        balance.ravel()[j] += flow
        # Each edge list is flattened with its face-normal axis FIRST.
        # Restore the public (z, y, x) order, including on the two lateral faces.
        normal_first_shape = np.moveaxis(ids, axis, 0)[:-1].shape
        flux.append(np.moveaxis(flow.reshape(normal_first_shape), 0, axis))
    cuts = flux[0].sum(axis=(1, 2))
    errors = dict(
        energy_rel=float(abs(net - out_bottom.sum()) / power),
        cut_rel=float(abs(cuts - net).max() / power),
        residual_l1_rel=float(abs(balance).sum() / power),
    )
    if not all(math.isfinite(x) and x < 1e-6 for x in errors.values()):
        raise ArithmeticError(f"Failed steady balance: {errors}")
    amb = cooling.ambient_c
    rise = float(np.sum(top_rise * weights))
    row = dict(
        cells=int(ids.size),
        shape_zyx=list(shape),
        layer_cells_z=repeats.tolist(),
        input_w=power,
        source_type="prescribed uniform top-surface heat flux",
        top_out_w=float(out_top.sum()),
        bottom_out_w=float(out_bottom.sum()),
        source_surface_c=amb + rise,
        peak_top_surface_c=amb + float(top_rise.max()),
        source_to_ambient_k_w=rise / power,
        downward_cut_w=cuts.tolist(),
        z_mean_c=(amb + t.mean(axis=(1, 2))).tolist(),
        **errors,
    )
    if fields:
        row["fields"] = dict(
            x_edges_mm=ex.tolist(),
            y_edges_mm=ey.tolist(),
            z_edges_mm=np.r_[0, np.cumsum(dz) * 1000].tolist(),
            temperature_c=(amb + t).tolist(),
            top_c=(amb + top_rise).tolist(),
            bottom_c=(amb + bottom_rise).tolist(),
            source_w=q.tolist(),
            top_out_w=out_top.tolist(),
            bottom_out_w=out_bottom.tolist(),
            internal_w={key: f.tolist() for key, f in zip(("z", "y", "x"), flux, strict=True)},
        )
        if fill is not None:
            row["fields"]["copper_fraction"] = fill.tolist()
    return row


def board_pad_study(
    board: BoardGeometry,
    *,
    refdes: str,
    pin: str,
    side_mm: float,
    power_w: float,
    cooling: SurfaceCooling,
    assume_nominal_materials: bool = False,
    levels=(1, 2, 4),
    fields=False,
    compare_foil_mixing=False,
):
    """Isolated two-foil FR4 square. Explicit scenario only, never a junction prediction."""
    if type(compare_foil_mixing) is not bool:
        raise ValueError("compare_foil_mixing must be boolean")
    if assume_nominal_materials is not True:
        raise ValueError("Confirm nominal Cu/FR4 and dielectric infill assumptions explicitly")
    if (
        type(fields) is not bool
        or not isinstance(levels, tuple)
        or not 1 <= len(levels) <= 4
        or any(type(n) is not int or not 1 <= n <= 4 for n in levels)
        or tuple(sorted(set(levels))) != levels
    ):
        raise ValueError("Expected boolean fields and increasing levels in 1..4")
    _number(side_mm, 0.05, 100, "side mm")
    stack = sorted(board.stackup, key=lambda s: s.index)
    if (
        [s.kind for s in stack] != ["copper", "dielectric", "copper"]
        or len({s.name for s in stack}) != 3
        or len({s.index for s in stack}) != 3
    ):
        raise ValueError("Need exactly two foils and a single dielectric")
    props = ThermalMaterialProps()
    core = stack[1]
    if str(core.material).strip().lower() not in {"fr4", "fr-4"}:
        raise ValueError("Need explicit FR4 core")
    layers = []
    missing = []
    for i, s in enumerate(stack):
        _number(s.thickness_m, 1e-6, 0.01, "layer thickness m")
        if s.assumed or s.thermal_k_xy_w_per_mk is not None or s.thermal_k_z_w_per_mk is not None:
            raise ValueError("Assumed stack dimensions or custom conductivity not supported")
        if i != 1:
            names = {"cu", "copper", "铜", "铜箔", "copper foil", "annealed copper"}
            if str(s.material).strip().lower() not in names or s.coverage != 1:
                raise ValueError("Need geometry-resolved copper")
            rec = s.foil_record
            if rec is not None:
                if not isinstance(rec, (list, tuple)) or len(rec) != 2:
                    raise ValueError("Malformed foil evidence")
                raw, t = rec
                _number(t, 1e-6, 0.01, "original foil thickness m")
                if not math.isclose(t, s.thickness_m):
                    raise ValueError("Inconsistent copper thickness")
                if raw is None or str(raw).strip() in {"", "-", "—"}:
                    missing.append(i)
                elif str(raw).strip().lower() not in names:
                    raise ValueError("Unsupported foil material")
        layers.append(Slab(s.thickness_m * 1000, props.k_fr4_xy_w_per_mk, props.k_fr4_z_w_per_mk))
    layers = tuple(layers)
    pads = [p for p in board.pads if (p.refdes, p.pin) == (refdes, pin)]
    if not refdes or not pin or len(pads) != 1:
        raise ValueError("Specify one unique top pad")
    pad = pads[0]
    if (
        pad.is_placeholder
        or not pad.is_conductive
        or pad.layer != stack[0].name
        or pad.drill_mm
        or pad.drill_outline_mm
        or not pad.copper_polygons
    ):
        raise ValueError("Need a top SMD pad with physical polygons")
    lands = []
    for poly in pad.copper_polygons:
        geom = shapely.Polygon(poly.exterior_mm, poly.holes_mm)
        if poly.layer != pad.layer or not geom.is_valid or geom.is_empty:
            raise ValueError("Invalid top pad polygon")
        lands.append(geom)
    source = shapely.union_all(lands)
    x, y = pad.x_mm, pad.y_mm
    for pos in (x, y):
        _number(pos, -1e5, 1e5, "pad position mm")
    h = side_mm / 2
    bounds = (x - h, y - h, x + h, y + h)
    roi = shapely.box(*bounds)
    if (
        not board.outline
        or len(board.outline.exterior_mm) < 3
        or not shapely.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).is_valid
        or not board_thermal_domain(board).covers(roi)
    ):
        raise ValueError("Coupon must fit explicit board outline without cutouts")
    for via in board.vias:
        for coord in (via.x_mm, via.y_mm):
            _number(coord, -1e5, 1e5, "via position")
        _number(via.drill_mm, 1e-6, 100, "via drill mm")
        _number(via.pad_mm, via.drill_mm, 100, "via diameter mm")
        if roi.distance(shapely.Point(via.x_mm, via.y_mm)) <= via.pad_mm / 2:
            raise ValueError("Via lands inside coupon not supported")
    for hole in board.pads:
        for coord in (hole.x_mm, hole.y_mm):
            _number(coord, -1e5, 1e5, "pad position")
        d = hole.drill_mm
        _number(d, 0, 100, "drill mm")
        if d and roi.distance(shapely.Point(hole.x_mm, hole.y_mm)) <= d / 2:
            raise ValueError("Drills and vias inside coupon not supported")
        outline = getattr(hole, "drill_outline_mm", ())
        if outline and roi.intersects(shapely.Polygon(outline)):
            raise ValueError("Slots inside coupon not supported")
    # A polygon on the same net elsewhere on the board is not local fill
    # evidence. Without a reliable per-fragment owner ID, this test can confirm
    # local overlap only; it cannot certify that every fill fragment is present.
    local_pours = []
    for pour in board.pours:
        shape = shapely.Polygon(pour.exterior_mm)
        if not shape.envelope.intersects(roi):
            continue
        if not shape.is_valid or shape.is_empty:
            raise ValueError("Invalid copper pour outline")
        region = roi.intersection(shape)
        if region.area == 0:
            continue
        for poly in board.polygons:
            if (poly.net, poly.layer) != (pour.net, pour.layer):
                continue
            geom = shapely.Polygon(poly.exterior_mm, poly.holes_mm)
            if not geom.envelope.intersects(region):
                continue
            if not geom.is_valid:
                raise ValueError("Invalid local copper fill")
            if region.intersection(geom).area > 0:
                break
        else:
            raise ValueError("Unresolved copper pour: no matching positive-area fill inside coupon")
        local_pours.append(pour.pour_id)
    runs = []
    for n in levels:
        grid = _grid(bounds, layers, source, power_w, cooling, n)
        ex, ey, _, _ = grid
        dx = ex[1] - ex[0]
        dy = ey[1] - ey[0]
        cover = compute_board_thermal_copper_fill(
            board,
            (stack[0].name, stack[2].name),
            (ex[1:] + ex[:-1]) / 2,
            (ey[1:] + ey[:-1]) / 2,
            dx,
            dy,
        )
        fill = np.zeros((3, len(ey) - 1, len(ex) - 1))
        fill[[0, 2]] = cover
        if not np.isfinite(fill).all() or fill.min() < -1e-8 or fill.max() > 1 + 1e-8:
            raise ValueError("Invalid copper fraction")
        fill = np.clip(fill, 0, 1)
        footprint = grid[-1] * source.area
        if np.any(footprint > fill[0] * dx * dy + 1e-8):
            raise ValueError("Source not covered by top copper")
        row = _volume(
            grid, layers, power_w, cooling, fields and n == levels[-1], fill, props.k_cu_w_per_mk
        )
        row.update(
            refinement=n,
            foil_area_mm2=(fill[[0, 2]].sum(axis=(1, 2)) * dx * dy).tolist(),
            delta_source_k=abs(row["source_surface_c"] - runs[-1]["source_surface_c"])
            if runs
            else None,
        )
        fractions = fill[[0, 2]]
        row["mixed_xy_cells_per_foil"] = (
            ((fractions > 1e-8) & (fractions < 1 - 1e-8)).sum(axis=(1, 2)).tolist()
        )
        if compare_foil_mixing:
            alternate = _volume(
                grid, layers, power_w, cooling, False, fill, props.k_cu_w_per_mk, series_xy=True
            )
            row["mixing_sensitivity"] = dict(
                alternative="series XY only; identical Z mixing, source and boundary conditions",
                source_surface_c=alternate["source_surface_c"],
                delta_source_k=alternate["source_surface_c"] - row["source_surface_c"],
                top_out_w=alternate["top_out_w"],
                bottom_out_w=alternate["bottom_out_w"],
                energy_rel=alternate["energy_rel"],
                interpretation="scenario difference, not an error bound or connectivity test",
            )
        runs.append(row)
    trend = "insufficient_levels"
    direction = "insufficient_levels"
    if len(runs) >= 3:
        values = np.array([row["source_surface_c"] for row in runs])
        increments = np.diff(values)
        direction = "reversal" if increments.min() < 0 < increments.max() else "monotone"
        changes = [row["delta_source_k"] for row in runs[1:]]
        trend = (
            "shrinking"
            if all(a > b for a, b in zip(changes, changes[1:], strict=False))
            else "not_shrinking"
        )
    finest = runs[-1]
    audit = ConservationAudit(
        checked=True,
        passed=True,
        energy_rel_error=float(finest["energy_rel"]),
        max_interior_residual=float(finest["residual_l1_rel"]),
        tolerance=1e-6,
        notes=(f"cut_rel={finest['cut_rel']:.3e}",),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Anisotropic_Steady_FVM_Coupon",
        material_basis="nominal_assumed",
        validity_bounds=(
            "Two-foil FR4 square ROI with adiabatic lateral walls",
            "Area-weighted copper/FR4 cell conductivity",
        ),
        failure_conditions=(
            "Lateral heat spreading across ROI cut edges",
            "Vias or drills inside ROI (use board_roi_thermal_3d)",
            "Device junction temperature prediction",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()
    return seal_structured_dict(
        dict(
            source_delta_trend=trend,
            source_direction=direction,
            spatial_accuracy="unverified",
            scope=("Board surface scenario, insulated sides. No junction or measurement."),
            bounds_mm=list(bounds),
            source_area_mm2=float(source.area),
            cooling=asdict(cooling),
            thickness_mm=[s.thickness_mm for s in layers],
            missing_foil_material_indices=missing,
            local_pour_overlap_ids=local_pours,
            pour_check="Local same-net, same-layer positive-area overlap only; not completeness.",
            compare_foil_mixing=compare_foil_mixing,
            nominal_k_w_mk=dict(
                copper=props.k_cu_w_per_mk,
                fr4_xy=props.k_fr4_xy_w_per_mk,
                fr4_z=props.k_fr4_z_w_per_mk,
            ),
            mixing=("Area-weighted conductivity, FR4 infill. Fine gaps may be bridged."),
            levels=runs,
            provenance=provenance,
        ),
        build_payload(surface="cli"),
    )


@dataclass(frozen=True, slots=True)
class _RoiSlab:
    name: str
    kind: Literal["copper", "dielectric"]
    thickness_mm: float
    k_xy_w_mk: float
    k_z_w_mk: float
    cu_index: int | None = None


@dataclass(frozen=True, slots=True)
class _VolumeVia:
    x_mm: float
    y_mm: float
    drill_mm: float
    pad_mm: float
    start_layer: str
    end_layer: str
    plating_m: float
    fill_k_w_per_mk: float


@dataclass(frozen=True, slots=True)
class _PadHeatSource:
    pin: str
    layer: str
    geometry: shapely.geometry.base.BaseGeometry
    power_w: float


def _pad_geometry_mm(pad: Any) -> shapely.geometry.base.BaseGeometry:
    if getattr(pad, "copper_polygons", ()):
        parts = []
        for cp in pad.copper_polygons:
            geom = shapely.Polygon(cp.exterior_mm, cp.holes_mm)
            if not geom.is_valid:
                geom = geom.buffer(0)
            if not geom.is_empty and geom.area > 0.0:
                parts.append(geom)
        if parts:
            return shapely.union_all(parts)
    w = max(float(getattr(pad, "width_mm", 0.0)), 0.0)
    h = max(float(getattr(pad, "height_mm", 0.0)), 0.0)
    if w > 0.0 and h > 0.0:
        cx = float(pad.x_mm)
        cy = float(pad.y_mm)
        return shapely.box(cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h)
    raise ValueError(f"Pad {getattr(pad, 'refdes', '')}.{getattr(pad, 'pin', '')} has empty area")


def _extract_roi_vias(board: BoardGeometry, cu_names: set[str]) -> list[_VolumeVia]:
    out: list[_VolumeVia] = []
    tol = 0.05
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def _bucket(x: float, y: float) -> tuple[int, int]:
        return math.floor(x / tol), math.floor(y / tol)

    pad_by_xy = {
        (round(float(p.x_mm), 6), round(float(p.y_mm), 6)): p
        for p in board.pads
        if p.is_conductive and p.plated and p.drill_mm > 0.0
    }
    ordered_cu = board.copper_layers()
    top_name = ordered_cu[0].name if ordered_cu else ""
    bot_name = ordered_cu[-1].name if ordered_cu else ""

    for v in board.vias:
        if not math.isfinite(v.drill_mm) or v.drill_mm <= 0.0:
            continue
        if v.start_layer not in cu_names or v.end_layer not in cu_names:
            continue
        if v.start_layer == v.end_layer:
            continue
        p_match = (
            pad_by_xy.get((round(float(v.x_mm), 6), round(float(v.y_mm), 6)))
            if v.is_tht_pad
            else None
        )
        soldered = v.is_tht_pad and not (p_match is not None and p_match.is_footprint_via)
        fill_k = float(v.fill_k_w_per_mk) or (55.0 if soldered else 0.0)
        pad_d = max(float(v.pad_mm), float(v.drill_mm))
        if p_match is not None:
            pad_d = max(pad_d, float(p_match.width_mm), float(p_match.height_mm))
        out.append(
            _VolumeVia(
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                drill_mm=float(v.drill_mm),
                pad_mm=pad_d,
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                plating_m=max(float(v.plating_m), 1.0e-6),
                fill_k_w_per_mk=max(fill_k, 0.0),
            )
        )
        buckets.setdefault(_bucket(v.x_mm, v.y_mm), []).append((v.x_mm, v.y_mm))

    for p in board.pads:
        if not p.is_conductive or not p.plated or p.drill_mm <= 0.0 or len(ordered_cu) < 2:
            continue
        bi, bj = _bucket(p.x_mm, p.y_mm)
        if any(
            abs(p.x_mm - vx) < tol and abs(p.y_mm - vy) < tol
            for u in (bi - 1, bi, bi + 1)
            for w in (bj - 1, bj, bj + 1)
            for vx, vy in buckets.get((u, w), ())
        ):
            continue
        pad_d = max(float(p.drill_mm), float(p.width_mm), float(p.height_mm))
        out.append(
            _VolumeVia(
                x_mm=float(p.x_mm),
                y_mm=float(p.y_mm),
                drill_mm=float(p.drill_mm),
                pad_mm=pad_d,
                start_layer=top_name,
                end_layer=bot_name,
                plating_m=20.0e-6,
                fill_k_w_per_mk=55.0 if p.refdes and not p.is_footprint_via else 0.0,
            )
        )
        buckets.setdefault((bi, bj), []).append((p.x_mm, p.y_mm))
    return out


def _prepare_roi_stackup(
    board: BoardGeometry,
    *,
    ambient_c: float,
    assume_nominal_materials: bool,
    nominal_copper_385: bool,
) -> tuple[list[_RoiSlab], tuple[str, ...], float, float, float, str]:
    ordered = board.ordered_stackup()
    if not ordered:
        raise ValueError("Board stackup is empty")
    cu_layers = [s for s in ordered if s.kind == "copper"]
    if len(cu_layers) < 2:
        raise ValueError("board_roi_thermal_3d requires at least two copper layers")

    cu_names_valid = {"cu", "copper", "铜", "铜箔", "copper foil", "annealed copper"}
    fr4_props_nom = fr4_properties()
    k_cu_nom = copper_thermal_conductivity(ambient_c, nominal_385=nominal_copper_385)

    first_cu_idx = cu_layers[0].index
    last_cu_idx = cu_layers[-1].index
    r_coat_top = 0.0
    r_coat_bot = 0.0
    z_top_offset_mm = 0.0

    used_nominal = False
    used_override = False
    slabs: list[_RoiSlab] = []
    cu_counter = 0

    for s in ordered:
        validate_positive_finite(s.thickness_m, f"layer {s.name!r} thickness_m")
        t_mm = float(s.thickness_m) * 1.0e3
        if s.assumed and not assume_nominal_materials:
            raise ValueError(
                f"Stackup layer {s.name!r} has assumed fields {s.assumed}; "
                "set assume_nominal_materials=True to proceed"
            )
        if s.assumed:
            used_nominal = True

        if s.kind in {"solder_mask", "silkscreen"}:
            default_k = SOLDER_MASK_K if s.kind == "solder_mask" else 0.20
            if s.thermal_k_z_w_per_mk is not None:
                kz = validate_positive_finite(
                    s.thermal_k_z_w_per_mk, f"{s.name}.thermal_k_z_w_per_mk"
                )
            else:
                if not assume_nominal_materials:
                    raise ValueError(
                        f"Coating layer {s.name!r} lacks thermal_k_z_w_per_mk; "
                        "set assume_nominal_materials=True to use nominal dielectric properties"
                    )
                kz = default_k
                used_nominal = True
            cov = max(0.0, min(float(s.coverage), 1.0))
            r_layer = float(s.thickness_m) * cov / kz
            if s.index < first_cu_idx:
                r_coat_top += r_layer
                z_top_offset_mm += t_mm
            elif s.index > last_cu_idx:
                r_coat_bot += r_layer
            continue

        if s.kind == "copper":
            mat_str = str(s.material or "").strip().lower()
            if s.foil_record is not None:
                raw_mat, raw_t = s.foil_record
                if raw_t is not None and not math.isclose(
                    float(raw_t), float(s.thickness_m), rel_tol=1e-6
                ):
                    raise ValueError(
                        f"Inconsistent copper thickness in foil_record for {s.name!r}"
                    )
                mat_missing = raw_mat is None or str(raw_mat).strip() in {"", "-", "—"}
                if mat_missing and not assume_nominal_materials:
                    raise ValueError(
                        f"Layer {s.name!r} has unresolved foil_record material; "
                        "set assume_nominal_materials=True to assume annealed copper"
                    )
                if (
                    not mat_missing
                    and str(raw_mat).strip().lower() not in cu_names_valid
                    and s.thermal_k_xy_w_per_mk is None
                ):
                    raise ValueError(
                        f"Unsupported foil material {raw_mat!r} on {s.name!r}"
                    )
            if s.thermal_k_xy_w_per_mk is not None and s.thermal_k_z_w_per_mk is not None:
                k_xy = validate_positive_finite(s.thermal_k_xy_w_per_mk, f"{s.name}.k_xy")
                k_z = validate_positive_finite(s.thermal_k_z_w_per_mk, f"{s.name}.k_z")
                used_override = True
            else:
                if not assume_nominal_materials:
                    raise ValueError(
                        f"Copper layer {s.name!r} lacks explicit thermal_k_xy/z_w_per_mk; "
                        "set assume_nominal_materials=True to use standard copper conductivity"
                    )
                if mat_str and mat_str not in cu_names_valid:
                    raise ValueError(f"Unsupported copper layer material {s.material!r}")
                k_xy = k_cu_nom
                k_z = k_cu_nom
                used_nominal = True
            slabs.append(
                _RoiSlab(
                    name=s.name,
                    kind="copper",
                    thickness_mm=t_mm,
                    k_xy_w_mk=k_xy,
                    k_z_w_mk=k_z,
                    cu_index=cu_counter,
                )
            )
            cu_counter += 1
        elif s.kind == "dielectric":
            if s.thermal_k_xy_w_per_mk is not None and s.thermal_k_z_w_per_mk is not None:
                k_xy = validate_positive_finite(s.thermal_k_xy_w_per_mk, f"{s.name}.k_xy")
                k_z = validate_positive_finite(s.thermal_k_z_w_per_mk, f"{s.name}.k_z")
                used_override = True
            else:
                if not assume_nominal_materials:
                    raise ValueError(
                        f"Dielectric layer {s.name!r} lacks explicit thermal_k_xy/z_w_per_mk; "
                        "set assume_nominal_materials=True to assume FR-4"
                    )
                k_xy = fr4_props_nom.k_xy_w_per_mk
                k_z = fr4_props_nom.k_z_w_per_mk
                used_nominal = True
            slabs.append(
                _RoiSlab(
                    name=s.name,
                    kind="dielectric",
                    thickness_mm=t_mm,
                    k_xy_w_mk=k_xy,
                    k_z_w_mk=k_z,
                    cu_index=None,
                )
            )
        else:
            raise ValueError(f"Unsupported stackup layer kind {s.kind!r}")

    # Synthesize FR-4 dielectric slabs if a minimal board only listed copper layers.
    has_diel = any(sl.kind == "dielectric" for sl in slabs)
    if not has_diel:
        if not assume_nominal_materials:
            raise ValueError(
                "Board stackup has no dielectric layers; set assume_nominal_materials=True"
            )
        used_nominal = True
        total_cu_mm = sum(sl.thickness_mm for sl in slabs)
        diel_each_mm = max((1.6 - total_cu_mm) / float(len(slabs) - 1), 0.1)
        expanded: list[_RoiSlab] = []
        for idx_s, sl in enumerate(slabs):
            expanded.append(sl)
            if idx_s < len(slabs) - 1:
                expanded.append(
                    _RoiSlab(
                        name=f"FR4_{idx_s + 1}",
                        kind="dielectric",
                        thickness_mm=diel_each_mm,
                        k_xy_w_mk=fr4_props_nom.k_xy_w_per_mk,
                        k_z_w_mk=fr4_props_nom.k_z_w_per_mk,
                        cu_index=None,
                    )
                )
        slabs = expanded

    if used_nominal:
        material_basis = "nominal_assumed"
    elif used_override:
        material_basis = "design_verified"
    else:
        material_basis = "nominal_assumed"
    cu_names = tuple(sl.name for sl in slabs if sl.kind == "copper")
    return slabs, cu_names, z_top_offset_mm, r_coat_top, r_coat_bot, material_basis


def _adaptive_z_repeats(
    slabs: Sequence[_RoiSlab],
    refinement: int,
    nx: int,
    ny: int,
    max_cells: int,
) -> np.ndarray:
    """Choose 1..3 z-sublayers per slab, adapting to thickness, refinement, and cell budget."""
    n_slabs = len(slabs)
    repeats = np.ones(n_slabs, dtype=np.int32)
    for i, sl in enumerate(slabs):
        if sl.kind == "copper":
            repeats[i] = min(3, refinement) if (n_slabs <= 7 and refinement >= 2) else 1
        else:
            if sl.thickness_mm >= 0.45:
                base = 3
            elif sl.thickness_mm >= 0.15:
                base = 2
            else:
                base = 1
            repeats[i] = min(3, max(base if refinement >= 2 else min(base, 2), min(3, refinement)))

    xy_cells = nx * ny
    while int(repeats.sum()) * xy_cells > max_cells:
        # First trim copper sublayers above 1, then thickest/multi-cell dielectric repeats.
        cu_trim = [i for i, sl in enumerate(slabs) if sl.kind == "copper" and repeats[i] > 1]
        if cu_trim:
            repeats[cu_trim[0]] -= 1
            continue
        diel_trim = [i for i in range(n_slabs) if repeats[i] > 1]
        if not diel_trim:
            raise ValueError(
                f"3D ROI mesh minimum {int(repeats.sum())}x{ny}x{nx}="
                f"{int(repeats.sum()) * xy_cells} cells exceeds max_cells={max_cells}"
            )
        worst = max(diel_trim, key=lambda idx: (repeats[idx], -slabs[idx].thickness_mm))
        repeats[worst] -= 1
    return repeats


def _build_25d_interpolator(res25: Thermal25DResult):
    z_coords = np.asarray(res25.layer_z_mm, dtype=np.float64)
    y_coords = np.asarray(res25.y_coords_mm, dtype=np.float64)
    x_coords = np.asarray(res25.x_coords_mm, dtype=np.float64)
    dt_arr = np.asarray(res25.temperature_c, dtype=np.float64) - float(res25.ambient_temp_c)

    # Sort coordinates if needed for RegularGridInterpolator.
    if len(z_coords) > 1 and z_coords[1] < z_coords[0]:
        z_order = np.argsort(z_coords)
        z_coords = z_coords[z_order]
        dt_arr = dt_arr[z_order, :, :]
    if len(y_coords) > 1 and y_coords[1] < y_coords[0]:
        y_order = np.argsort(y_coords)
        y_coords = y_coords[y_order]
        dt_arr = dt_arr[:, y_order, :]
    if len(x_coords) > 1 and x_coords[1] < x_coords[0]:
        x_order = np.argsort(x_coords)
        x_coords = x_coords[x_order]
        dt_arr = dt_arr[:, :, x_order]

    if len(z_coords) == 1:
        interp_2d = RegularGridInterpolator(
            (y_coords, x_coords),
            dt_arr[0],
            method="linear",
            bounds_error=False,
            fill_value=None,
        )

        def eval_pts(z_q: np.ndarray, y_q: np.ndarray, x_q: np.ndarray) -> np.ndarray:
            yc = np.clip(y_q, y_coords[0], y_coords[-1])
            xc = np.clip(x_q, x_coords[0], x_coords[-1])
            pts = np.column_stack((yc.ravel(), xc.ravel()))
            return interp_2d(pts).reshape(z_q.shape)

        return (
            eval_pts,
            float(x_coords[0]),
            float(x_coords[-1]),
            float(y_coords[0]),
            float(y_coords[-1]),
        )

    interp_3d = RegularGridInterpolator(
        (z_coords, y_coords, x_coords),
        dt_arr,
        method="linear",
        bounds_error=False,
        fill_value=None,
    )

    def eval_pts(z_q: np.ndarray, y_q: np.ndarray, x_q: np.ndarray) -> np.ndarray:
        zc = np.clip(z_q, z_coords[0], z_coords[-1])
        yc = np.clip(y_q, y_coords[0], y_coords[-1])
        xc = np.clip(x_q, x_coords[0], x_coords[-1])
        pts = np.column_stack((zc.ravel(), yc.ravel(), xc.ravel()))
        return interp_3d(pts).reshape(z_q.shape)

    return (
        eval_pts,
        float(x_coords[0]),
        float(x_coords[-1]),
        float(y_coords[0]),
        float(y_coords[-1]),
    )


def _build_linear_solver(matrix: csr_matrix):
    """Build a reusable solver/preconditioner for radiation fixed-point sweeps."""
    n = int(matrix.shape[0])
    if n <= 20_000:
        lu = splu(matrix.tocsc(), permc_spec="MMD_AT_PLUS_A")

        def solve_fn(
            mat: csr_matrix, rhs: np.ndarray, x0: np.ndarray | None = None
        ) -> tuple[np.ndarray, str]:
            del mat, x0
            return np.asarray(lu.solve(rhs), dtype=np.float64), "spsolve"

        return solve_fn, True

    try:
        import pyamg  # type: ignore[import-untyped]

        ml = pyamg.ruge_stuben_solver(
            matrix,
            presmoother=("gauss_seidel", {"sweep": "forward"}),
            postsmoother=("gauss_seidel", {"sweep": "backward"}),
        )
        pre = ml.aspreconditioner(cycle="V")

        def solve_amg(
            mat: csr_matrix, rhs: np.ndarray, x0: np.ndarray | None = None
        ) -> tuple[np.ndarray, str]:
            rhs_norm = float(np.linalg.norm(rhs))
            if rhs_norm == 0.0:
                return np.zeros(n, dtype=np.float64), "pyamg"
            sol, info = cg(
                mat,
                rhs,
                x0=x0,
                M=pre,
                rtol=1.0e-11,
                atol=0.0,
                maxiter=250,
                callback=lambda _: check_solver_cancelled(),
            )
            res_rel = float(np.linalg.norm(mat @ sol - rhs)) / max(rhs_norm, 1.0e-30)
            if info == 0 and np.all(np.isfinite(sol)) and res_rel < 1.0e-8:
                return np.asarray(sol, dtype=np.float64), "pyamg"
            lu_fb = splu(mat.tocsc(), permc_spec="MMD_AT_PLUS_A")
            return np.asarray(lu_fb.solve(rhs), dtype=np.float64), "splu"

        return solve_amg, False
    except Exception:
        lu = splu(matrix.tocsc(), permc_spec="MMD_AT_PLUS_A")

        def solve_lu(
            mat: csr_matrix, rhs: np.ndarray, x0: np.ndarray | None = None
        ) -> tuple[np.ndarray, str]:
            del mat, x0
            return np.asarray(lu.solve(rhs), dtype=np.float64), "splu"

        return solve_lu, True


def _solve_roi_level(
    *,
    board: BoardGeometry,
    bounds_mm: tuple[float, float, float, float],
    slabs: Sequence[_RoiSlab],
    cu_names: tuple[str, ...],
    z_top_offset_mm: float,
    r_coat_top: float,
    r_coat_bot: float,
    vias: Sequence[_VolumeVia],
    sources: Sequence[_PadHeatSource],
    ambient_c: float,
    top_h_w_m2k: float,
    bottom_h_w_m2k: float,
    bottom_isothermal: bool,
    emissivity: float,
    include_radiation: bool,
    lateral_bc: Literal["adiabatic", "robin_25d", "dirichlet_25d"],
    global_result: Thermal25DResult | None,
    board_domain: shapely.geometry.base.BaseGeometry | None,
    refinement: int,
    nx_base: int,
    max_cells: int,
    fields: bool,
) -> dict[str, Any]:
    check_solver_cancelled()
    x0, y0, x1, y1 = bounds_mm
    span_x = x1 - x0
    span_y = y1 - y0
    aspect = span_y / span_x
    nx = max(6, int(round(nx_base * refinement)))
    ny = max(6, int(round(nx_base * refinement * aspect)))

    repeats = _adaptive_z_repeats(slabs, refinement, nx, ny, max_cells)
    ex = np.linspace(x0, x1, nx + 1)
    ey = np.linspace(y0, y1, ny + 1)
    xc = 0.5 * (ex[:-1] + ex[1:])
    yc = 0.5 * (ey[:-1] + ey[1:])
    dx_mm = float(ex[1] - ex[0])
    dy_mm = float(ey[1] - ey[0])
    dx = dx_mm * 1.0e-3
    dy = dy_mm * 1.0e-3
    area = dx * dy

    # Copper fill per copper layer across ROI grid.
    cu_fill_2d = compute_board_thermal_copper_fill(board, cu_names, xc, yc, dx_mm, dy_mm)
    cu_fill_2d = np.clip(np.asarray(cu_fill_2d, dtype=np.float64), 0.0, 1.0)

    # Map z-sublayers to slabs.
    slab_id = np.repeat(np.arange(len(slabs)), repeats)
    nz = len(slab_id)
    dz_mm_1d = np.repeat(
        np.array([sl.thickness_mm for sl in slabs], dtype=np.float64) / repeats,
        repeats,
    )
    dz = (dz_mm_1d * 1.0e-3)[:, None, None]
    z_edges_rel_mm = np.r_[0.0, np.cumsum(dz_mm_1d)]
    z_c_mm = z_top_offset_mm + 0.5 * (z_edges_rel_mm[:-1] + z_edges_rel_mm[1:])

    # Track z-cell ranges for each copper layer index.
    cu_z_ranges: dict[int, tuple[int, int]] = {}
    cu_name_to_idx = {name: i for i, name in enumerate(cu_names)}
    for k in range(nz):
        c_idx = slabs[slab_id[k]].cu_index
        if c_idx is not None:
            if c_idx not in cu_z_ranges:
                cu_z_ranges[c_idx] = (k, k)
            else:
                cu_z_ranges[c_idx] = (cu_z_ranges[c_idx][0], k)

    k_fr4_ref = fr4_properties()
    kxy = np.empty((nz, ny, nx), dtype=np.float64)
    kz = np.empty((nz, ny, nx), dtype=np.float64)
    for k in range(nz):
        sl = slabs[slab_id[k]]
        if sl.kind == "copper" and sl.cu_index is not None:
            fill = cu_fill_2d[sl.cu_index]
            kxy[k] = k_fr4_ref.k_xy_w_per_mk + (sl.k_xy_w_mk - k_fr4_ref.k_xy_w_per_mk) * fill
            kz[k] = k_fr4_ref.k_z_w_per_mk + (sl.k_z_w_mk - k_fr4_ref.k_z_w_per_mk) * fill
        else:
            kxy[k] = sl.k_xy_w_mk
            kz[k] = sl.k_z_w_mk

    shape = (nz, ny, nx)
    n_grid = nz * ny * nx
    ids = np.arange(n_grid, dtype=np.int64).reshape(shape)

    half = (dz / (2.0 * area * kz), dy / (2.0 * dx * dz * kxy), dx / (2.0 * dy * dz * kxy))
    edge_u_list: list[np.ndarray] = []
    edge_v_list: list[np.ndarray] = []
    edge_g_list: list[np.ndarray] = []
    axis_slices: list[tuple[int, int]] = []
    offset = 0
    for axis, res in enumerate(half):
        nodes = np.moveaxis(ids, axis, 0)
        half_r = np.moveaxis(res, axis, 0)
        g_axis = (1.0 / (half_r[:-1] + half_r[1:])).ravel()
        u_axis = nodes[:-1].ravel()
        v_axis = nodes[1:].ravel()
        edge_u_list.append(u_axis)
        edge_v_list.append(v_axis)
        edge_g_list.append(g_axis)
        axis_slices.append((offset, offset + len(g_axis)))
        offset += len(g_axis)

    # Explicit thermal via chains with sub-cell radial spreading resistance correction R_sub.
    k_cu_via = float(np.mean([sl.k_xy_w_mk for sl in slabs if sl.kind == "copper"]))
    h_cell_m = math.sqrt(area)
    r_cell_m = math.sqrt(area / math.pi)
    roi_box = shapely.box(x0, y0, x1, y1)

    next_node = n_grid
    via_z_edges: list[tuple[int, int, float, int]] = []  # (u, v, g, z_cut_k)
    via_rad_u: list[np.ndarray] = []
    via_rad_v: list[np.ndarray] = []
    via_rad_g: list[np.ndarray] = []
    via_meta: list[tuple[int, int, int]] = []  # (first_via_node, n_span, k_lo)

    for via in vias:
        check_solver_cancelled()
        r_drill_mm = 0.5 * via.drill_mm
        r_pad_mm = max(0.5 * via.pad_mm, r_drill_mm)
        pad_circle = shapely.Point(via.x_mm, via.y_mm).buffer(r_pad_mm, quad_segs=16)
        if not roi_box.intersects(pad_circle):
            continue
        c_lo = min(cu_name_to_idx[via.start_layer], cu_name_to_idx[via.end_layer])
        c_hi = max(cu_name_to_idx[via.start_layer], cu_name_to_idx[via.end_layer])
        k_lo = cu_z_ranges[c_lo][0]
        k_hi = cu_z_ranges[c_hi][1]
        if k_hi <= k_lo:
            continue

        # Local grid window around the via pad.
        ix0 = max(0, int(np.searchsorted(ex, via.x_mm - r_pad_mm, side="right")) - 1)
        ix1 = min(nx, int(np.searchsorted(ex, via.x_mm + r_pad_mm, side="left")) + 1)
        iy0 = max(0, int(np.searchsorted(ey, via.y_mm - r_pad_mm, side="right")) - 1)
        iy1 = min(ny, int(np.searchsorted(ey, via.y_mm + r_pad_mm, side="left")) + 1)
        if ix0 >= ix1 or iy0 >= iy1:
            # Clamp nearest boundary cell if pad just touches ROI edge.
            ix0 = min(max(int(np.searchsorted(ex, via.x_mm) - 1), 0), nx - 1)
            ix1 = ix0 + 1
            iy0 = min(max(int(np.searchsorted(ey, via.y_mm) - 1), 0), ny - 1)
            iy1 = iy0 + 1

        loc_cells = shapely.box(
            ex[None, ix0:ix1],
            ey[iy0:iy1, None],
            ex[None, ix0 + 1 : ix1 + 1],
            ey[iy0 + 1 : iy1 + 1, None],
        )
        drill_circle = shapely.Point(via.x_mm, via.y_mm).buffer(r_drill_mm, quad_segs=16)
        annulus = (
            pad_circle.difference(drill_circle) if r_pad_mm > r_drill_mm * 1.001 else pad_circle
        )

        r_drill_m = mm_to_m(r_drill_mm)
        r_pad_m = mm_to_m(r_pad_mm)
        r_inner_m = max(r_drill_m - via.plating_m, 0.0)
        a_barrel = via_barrel_area_m2(2.0 * r_drill_m, via.plating_m)
        a_inner = math.pi * r_inner_m * r_inner_m
        ka_via = k_cu_via * a_barrel + max(via.fill_k_w_per_mk, 0.0) * a_inner

        n_span = k_hi - k_lo + 1
        v_nodes = np.arange(next_node, next_node + n_span, dtype=np.int64)
        next_node += n_span
        via_meta.append((int(v_nodes[0]), n_span, k_lo))

        for m in range(n_span - 1):
            k_curr = k_lo + m
            dz_pair = 0.5 * (float(dz[k_curr, 0, 0]) + float(dz[k_curr + 1, 0, 0]))
            via_z_edges.append((int(v_nodes[m]), int(v_nodes[m + 1]), ka_via / dz_pair, k_curr))

        ann_ov_raw = shapely.area(shapely.intersection(loc_cells, annulus))
        pad_ov_raw = shapely.area(shapely.intersection(loc_cells, pad_circle))

        for m in range(n_span):
            k_curr = k_lo + m
            sl = slabs[slab_id[k_curr]]
            dz_k = float(dz[k_curr, 0, 0])
            if sl.kind == "copper" and sl.cu_index is not None:
                loc_fill = cu_fill_2d[sl.cu_index, iy0:iy1, ix0:ix1]
                ov = ann_ov_raw * loc_fill
                if float(ov.sum()) <= 1.0e-18:
                    ov = pad_ov_raw * loc_fill
                is_endpoint = sl.cu_index in (c_lo, c_hi)
                has_copper = float(ov.sum()) > 1.0e-18
                if not has_copper:
                    ov = pad_ov_raw
                if float(ov.sum()) <= 1.0e-18:
                    jr = np.array([min(max(int(np.searchsorted(ey, via.y_mm) - 1), 0), ny - 1)])
                    jc = np.array([min(max(int(np.searchsorted(ex, via.x_mm) - 1), 0), nx - 1)])
                    pw = np.array([1.0], dtype=np.float64)
                else:
                    lr, lc = np.nonzero(ov > 0.0)
                    pw = ov[lr, lc] / float(ov.sum())
                    jr = iy0 + lr
                    jc = ix0 + lc

                if is_endpoint or has_copper:
                    if h_cell_m > r_drill_m and r_cell_m > r_pad_m:
                        r_sub = math.log(r_cell_m / r_pad_m) / (2.0 * math.pi * sl.k_xy_w_mk * dz_k)
                    else:
                        r_sub = (0.5 * math.log(max(r_pad_m / r_drill_m, 1.2))) / (
                            2.0 * math.pi * sl.k_xy_w_mk * dz_k
                        )
                    g_tot = 1.0 / max(r_sub, 1.0e-9)
                else:
                    # Antipad clearance: radial coupling through FR-4 only.
                    r_eff = max(r_cell_m, r_drill_m * 1.05)
                    g_tot = 2.0 * math.pi * k_fr4_ref.k_xy_w_per_mk * dz_k / max(
                        math.log(r_eff / r_drill_m), 0.1
                    )
            else:
                if float(pad_ov_raw.sum()) <= 1.0e-18:
                    jr = np.array([min(max(int(np.searchsorted(ey, via.y_mm) - 1), 0), ny - 1)])
                    jc = np.array([min(max(int(np.searchsorted(ex, via.x_mm) - 1), 0), nx - 1)])
                    pw = np.array([1.0], dtype=np.float64)
                else:
                    lr, lc = np.nonzero(pad_ov_raw > 0.0)
                    pw = pad_ov_raw[lr, lc] / float(pad_ov_raw.sum())
                    jr = iy0 + lr
                    jc = ix0 + lc
                r_eff = max(r_cell_m, r_drill_m * 1.05)
                g_tot = 2.0 * math.pi * sl.k_xy_w_mk * dz_k / max(
                    math.log(r_eff / r_drill_m), 0.1
                )

            via_rad_u.append(np.full(len(jr), v_nodes[m], dtype=np.int64))
            via_rad_v.append(ids[k_curr, jr, jc])
            via_rad_g.append(g_tot * pw)

    n_total = next_node
    if via_z_edges:
        vz_u = np.array([e[0] for e in via_z_edges], dtype=np.int64)
        vz_v = np.array([e[1] for e in via_z_edges], dtype=np.int64)
        vz_g = np.array([e[2] for e in via_z_edges], dtype=np.float64)
        vz_k = np.array([e[3] for e in via_z_edges], dtype=np.int64)
    else:
        vz_u = vz_v = np.zeros(0, dtype=np.int64)
        vz_g = np.zeros(0, dtype=np.float64)
        vz_k = np.zeros(0, dtype=np.int64)

    vr_u = np.concatenate(via_rad_u) if via_rad_u else np.zeros(0, dtype=np.int64)
    vr_v = np.concatenate(via_rad_v) if via_rad_v else np.zeros(0, dtype=np.int64)
    vr_g = np.concatenate(via_rad_g) if via_rad_g else np.zeros(0, dtype=np.float64)

    all_u = np.concatenate([*edge_u_list, vz_u, vr_u])
    all_v = np.concatenate([*edge_v_list, vz_v, vr_v])
    all_g = np.concatenate([*edge_g_list, vz_g, vr_g])

    base_matrix = coo_matrix(
        (
            np.r_[all_g, all_g, -all_g, -all_g],
            (np.r_[all_u, all_v, all_u, all_v], np.r_[all_u, all_v, all_v, all_u]),
        ),
        shape=(n_total, n_total),
    ).tocsr()
    base_diag = base_matrix.diagonal().copy()

    # Source heat injection on target copper layer(s).
    cells_2d = shapely.box(ex[None, :-1], ey[:-1, None], ex[None, 1:], ey[1:, None])
    q_inj_grid = np.zeros(shape, dtype=np.float64)
    pad_weight_records: list[tuple[str, int, np.ndarray, float]] = []
    total_power_w = 0.0
    for src in sources:
        c_idx = cu_name_to_idx[src.layer]
        k_lo, k_hi = cu_z_ranges[c_idx]
        # Mount on outer face of top/bottom copper, or top sublayer of internal copper.
        k_inj = k_hi if c_idx == len(cu_names) - 1 else k_lo
        ov = shapely.area(shapely.intersection(cells_2d, src.geometry))
        if float(ov.sum()) <= 1.0e-12:
            raise ValueError(f"Source pad {src.pin!r} on {src.layer!r} does not overlap ROI")
        # Avoid dumping watts into 100%-drilled cells when pad contains via drills.
        cu_w = ov * np.maximum(cu_fill_2d[c_idx], 1.0e-4)
        w_2d = cu_w / float(cu_w.sum())
        q_inj_grid[k_inj] += w_2d * src.power_w
        pad_weight_records.append((src.pin, k_inj, w_2d, src.power_w))
        total_power_w += src.power_w

    # Precompute lateral boundary conductances and reference temperature rises.
    lat_diag = np.zeros(shape, dtype=np.float64)
    lat_rhs = np.zeros(shape, dtype=np.float64)
    lat_terms: list[tuple[tuple[Any, ...], np.ndarray, np.ndarray]] = []
    if lateral_bc != "adiabatic":
        if global_result is None:
            raise ValueError("global_result is required for robin_25d / dirichlet_25d lateral_bc")
        eval_25d, xg_min, xg_max, yg_min, yg_max = _build_25d_interpolator(global_result)
        d_ext_nom_mm = 0.5 * float(global_result.dx_mm)

        # Check which ROI edges sit on the physical board boundary (air exterior).
        dom_bounds = board_domain.bounds if board_domain is not None else None
        tol_edge = 1.0e-3

        def _add_face(
            slc: tuple[Any, ...],
            z_pts: np.ndarray,
            y_pts: np.ndarray,
            x_pts: np.ndarray,
            k_face: np.ndarray,
            half_r: np.ndarray,
            a_face: np.ndarray,
            is_board_edge: bool,
            d_ext_m: float,
            h_edge_conv: float,
        ) -> None:
            if is_board_edge:
                h_tot = h_edge_conv + (
                    float(linearized_radiation_h(ambient_c, ambient_c, emissivity))
                    if include_radiation and emissivity > 0.0
                    else 0.0
                )
                if h_tot <= 0.0:
                    return
                r_ext = 1.0 / (h_tot * a_face)
                g_lat = 1.0 / (half_r + r_ext)
                t_ref = np.zeros_like(g_lat)
            else:
                t_ref = eval_25d(z_pts, y_pts, x_pts)
                if lateral_bc == "dirichlet_25d" or d_ext_m <= 1.0e-9:
                    g_lat = 1.0 / half_r
                else:
                    r_ext = d_ext_m / (k_face * a_face)
                    g_lat = 1.0 / (half_r + r_ext)
            lat_diag[slc] += g_lat
            lat_rhs[slc] += g_lat * t_ref
            lat_terms.append((slc, g_lat, t_ref))

        h_edge_mean = 0.5 * (top_h_w_m2k + bottom_h_w_m2k)
        # West (x = x0, i = 0)
        d_w_mm = max(0.0, min(d_ext_nom_mm, x0 - xg_min)) if lateral_bc == "robin_25d" else 0.0
        is_edge_w = dom_bounds is not None and x0 <= dom_bounds[0] + tol_edge
        _add_face(
            (slice(None), slice(None), 0),
            np.broadcast_to(z_c_mm[:, None], (nz, ny)),
            np.broadcast_to(yc[None, :], (nz, ny)),
            np.full((nz, ny), x0 - d_w_mm),
            kxy[:, :, 0],
            half[2][:, :, 0],
            dy * dz[:, 0, :],
            is_edge_w,
            mm_to_m(d_w_mm),
            h_edge_mean,
        )
        # East (x = x1, i = nx - 1)
        d_e_mm = max(0.0, min(d_ext_nom_mm, xg_max - x1)) if lateral_bc == "robin_25d" else 0.0
        is_edge_e = dom_bounds is not None and x1 >= dom_bounds[2] - tol_edge
        _add_face(
            (slice(None), slice(None), nx - 1),
            np.broadcast_to(z_c_mm[:, None], (nz, ny)),
            np.broadcast_to(yc[None, :], (nz, ny)),
            np.full((nz, ny), x1 + d_e_mm),
            kxy[:, :, -1],
            half[2][:, :, -1],
            dy * dz[:, 0, :],
            is_edge_e,
            mm_to_m(d_e_mm),
            h_edge_mean,
        )
        # South (y = y0, j = 0)
        d_s_mm = max(0.0, min(d_ext_nom_mm, y0 - yg_min)) if lateral_bc == "robin_25d" else 0.0
        is_edge_s = dom_bounds is not None and y0 <= dom_bounds[1] + tol_edge
        _add_face(
            (slice(None), 0, slice(None)),
            np.broadcast_to(z_c_mm[:, None], (nz, nx)),
            np.full((nz, nx), y0 - d_s_mm),
            np.broadcast_to(xc[None, :], (nz, nx)),
            kxy[:, 0, :],
            half[1][:, 0, :],
            dx * dz[:, 0, :],
            is_edge_s,
            mm_to_m(d_s_mm),
            h_edge_mean,
        )
        # North (y = y1, j = ny - 1)
        d_n_mm = max(0.0, min(d_ext_nom_mm, yg_max - y1)) if lateral_bc == "robin_25d" else 0.0
        is_edge_n = dom_bounds is not None and y1 >= dom_bounds[3] - tol_edge
        _add_face(
            (slice(None), ny - 1, slice(None)),
            np.broadcast_to(z_c_mm[:, None], (nz, nx)),
            np.full((nz, nx), y1 + d_n_mm),
            np.broadcast_to(xc[None, :], (nz, nx)),
            kxy[:, -1, :],
            half[1][:, -1, :],
            dx * dz[:, 0, :],
            is_edge_n,
            mm_to_m(d_n_mm),
            h_edge_mean,
        )

    # Top/bottom film + optional linearized surface radiation + coating resistance loop.
    rt = half[0][0]
    rb = half[0][-1]
    q_top_inj = q_inj_grid[0]
    q_bot_inj = q_inj_grid[-1] if nz > 1 else np.zeros((ny, nx), dtype=np.float64)

    t_full = np.zeros(n_total, dtype=np.float64)
    top_rise_surf = np.zeros((ny, nx), dtype=np.float64)
    bot_rise_surf = np.zeros((ny, nx), dtype=np.float64)
    n_rad_loops = 15 if (include_radiation and emissivity > 0.0) else 1
    rad_iters = 0
    solver_used = "spsolve"
    work_mat = base_matrix.copy()
    cached_solver = None
    needs_refactor = True

    def _film_eff(
        h_conv: float, h_rad: np.ndarray | float, r_coat: float
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        h_tot = h_conv + h_rad
        if r_coat > 0.0:
            denom = 1.0 + r_coat * h_tot
            h_eff = h_tot / denom
            frac_conv = h_conv / np.maximum(h_tot, 1.0e-30)
            frac_rad = h_rad / np.maximum(h_tot, 1.0e-30)
        else:
            h_eff = h_tot
            frac_conv = h_conv / np.maximum(h_tot, 1.0e-30)
            frac_rad = h_rad / np.maximum(h_tot, 1.0e-30)
        return (
            np.broadcast_to(h_eff, (ny, nx)),
            np.broadcast_to(frac_conv, (ny, nx)),
            np.broadcast_to(frac_rad, (ny, nx)),
        )

    for rad_it in range(1, n_rad_loops + 1):
        rad_iters = rad_it
        if include_radiation and emissivity > 0.0:
            h_rad_top = linearized_radiation_h(ambient_c + top_rise_surf, ambient_c, emissivity)
            h_rad_bot = (
                np.zeros((ny, nx), dtype=np.float64)
                if bottom_isothermal
                else linearized_radiation_h(ambient_c + bot_rise_surf, ambient_c, emissivity)
            )
        else:
            h_rad_top = 0.0
            h_rad_bot = 0.0

        h_eff_top, f_conv_top, f_rad_top = _film_eff(top_h_w_m2k, h_rad_top, r_coat_top)
        top_g = area * h_eff_top
        gt = top_g / (1.0 + top_g * rt)

        if bottom_isothermal:
            h_eff_bot = np.zeros((ny, nx), dtype=np.float64)
            f_conv_bot = np.zeros((ny, nx), dtype=np.float64)
            f_rad_bot = np.zeros((ny, nx), dtype=np.float64)
            bot_g = np.zeros((ny, nx), dtype=np.float64)
            gb = 1.0 / rb
        else:
            h_eff_bot, f_conv_bot, f_rad_bot = _film_eff(bottom_h_w_m2k, h_rad_bot, r_coat_bot)
            bot_g = area * h_eff_bot
            gb = bot_g / (1.0 + bot_g * rb)

        diag_vec = base_diag.copy()
        diag_grid = diag_vec[:n_grid].reshape(shape)
        diag_grid += lat_diag
        diag_grid[0] += gt
        diag_grid[-1] += gb
        work_mat.setdiag(diag_vec)

        rhs = np.zeros(n_total, dtype=np.float64)
        rhs_grid = rhs[:n_grid].reshape(shape)
        rhs_grid += q_inj_grid + lat_rhs
        rhs_grid[0] -= q_top_inj
        rhs_grid[0] += q_top_inj / (1.0 + top_g * rt)
        if nz > 1:
            rhs_grid[-1] -= q_bot_inj
            rhs_grid[-1] += 0.0 if bottom_isothermal else q_bot_inj / (1.0 + bot_g * rb)

        if cached_solver is None or needs_refactor:
            cached_solver, needs_refactor = _build_linear_solver(work_mat)
        t_new, solver_used = cached_solver(work_mat, rhs, t_full if rad_it > 1 else None)
        t_grid_new = t_new[:n_grid].reshape(shape)
        top_surf_new = (t_grid_new[0] + q_top_inj * rt) / (1.0 + top_g * rt)
        if bottom_isothermal:
            bot_surf_new = np.zeros((ny, nx), dtype=np.float64)
        else:
            bot_surf_new = (t_grid_new[-1] + q_bot_inj * rb) / (1.0 + bot_g * rb)

        max_diff = max(
            float(np.max(np.abs(top_surf_new - top_rise_surf))),
            float(np.max(np.abs(bot_surf_new - bot_rise_surf))),
        )
        t_full = t_new
        top_rise_surf = top_surf_new
        bot_rise_surf = bot_surf_new
        if not (include_radiation and emissivity > 0.0) or max_diff <= 1.0e-4:
            break

    t_grid = t_full[:n_grid].reshape(shape)
    if not np.isfinite(t_full).all():
        raise ArithmeticError("Non-finite steady 3D temperature solution")

    out_top = top_g * top_rise_surf
    out_bot = gb * t_grid[-1] + q_bot_inj if bottom_isothermal else bot_g * bot_rise_surf

    top_conv_w = float(np.sum(out_top * f_conv_top))
    top_rad_w = float(np.sum(out_top * f_rad_top))
    bot_conv_w = 0.0 if bottom_isothermal else float(np.sum(out_bot * f_conv_bot))
    bot_rad_w = 0.0 if bottom_isothermal else float(np.sum(out_bot * f_rad_bot))

    # Lateral boundary fluxes per z-layer (+ leaving ROI).
    lat_out_z = np.zeros(nz, dtype=np.float64)
    for slc, g_lat, t_ref in lat_terms:
        q_face = g_lat * (t_grid[slc] - t_ref)
        lat_out_z += q_face.sum(axis=-1) if q_face.ndim == 2 else q_face

    # Cell-by-cell balance across ALL nodes (grid + via chains).
    balance_full = np.zeros(n_total, dtype=np.float64)
    bal_grid = balance_full[:n_grid].reshape(shape)
    bal_grid += q_inj_grid
    bal_grid[0] -= out_top
    bal_grid[-1] -= out_bot
    for slc, g_lat, t_ref in lat_terms:
        bal_grid[slc] -= g_lat * (t_grid[slc] - t_ref)

    flux_axes: list[np.ndarray] = []
    for axis, (s_idx, e_idx) in enumerate(axis_slices):
        u_ax = all_u[s_idx:e_idx]
        v_ax = all_v[s_idx:e_idx]
        g_ax = all_g[s_idx:e_idx]
        flow = (t_full[u_ax] - t_full[v_ax]) * g_ax
        np.add.at(balance_full, u_ax, -flow)
        np.add.at(balance_full, v_ax, flow)
        normal_first = np.moveaxis(ids, axis, 0)[:-1].shape
        flux_axes.append(np.moveaxis(flow.reshape(normal_first), 0, axis))

    via_cut_z = np.zeros(max(nz - 1, 0), dtype=np.float64)
    if len(vz_u):
        v_flow = (t_full[vz_u] - t_full[vz_v]) * vz_g
        np.add.at(balance_full, vz_u, -v_flow)
        np.add.at(balance_full, vz_v, v_flow)
        np.add.at(via_cut_z, vz_k, v_flow)
    if len(vr_u):
        r_flow = (t_full[vr_u] - t_full[vr_v]) * vr_g
        np.add.at(balance_full, vr_u, -r_flow)
        np.add.at(balance_full, vr_v, r_flow)

    cuts = flux_axes[0].sum(axis=(1, 2)) + via_cut_z if nz > 1 else np.zeros(0, dtype=np.float64)
    expected_cuts = np.cumsum(q_inj_grid.sum(axis=(1, 2)) - lat_out_z)[:-1] - float(out_top.sum())
    p_ref = max(total_power_w, float(np.sum(np.abs(lat_out_z))), 1.0e-12)

    energy_rel = float(
        abs(total_power_w - float(out_top.sum()) - float(out_bot.sum()) - float(lat_out_z.sum()))
        / p_ref
    )
    cut_rel = float(np.max(np.abs(cuts - expected_cuts)) / p_ref) if nz > 1 else 0.0
    residual_l1_rel = float(np.sum(np.abs(balance_full)) / p_ref)

    if not all(math.isfinite(x) and x < 1.0e-6 for x in (energy_rel, cut_rel, residual_l1_rel)):
        raise ArithmeticError(
            f"3D ROI conservation check failed: energy_rel={energy_rel}, cut_rel={cut_rel}, "
            f"residual_l1_rel={residual_l1_rel}"
        )

    # Pad/source temperatures and per-via axial heat flow.
    pad_temps: dict[str, dict[str, float]] = {}
    weighted_src_rise = 0.0
    for pin, k_inj, w_2d, p_w in pad_weight_records:
        if k_inj == 0:
            surf_rise = top_rise_surf
        elif k_inj == nz - 1:
            surf_rise = bot_rise_surf
        else:
            surf_rise = t_grid[k_inj]
        mask = w_2d > 0.0
        mean_c = ambient_c + float(np.sum(surf_rise * w_2d))
        peak_c = ambient_c + float(np.max(surf_rise[mask]))
        pad_temps[pin] = {"mean_c": mean_c, "peak_c": peak_c, "power_w": float(p_w)}
        weighted_src_rise += (mean_c - ambient_c) * float(p_w)
    src_rise_mean = weighted_src_rise / max(total_power_w, 1.0e-30)

    mid_k = max(0, (nz - 1) // 2)
    via_heat_mid_w = float(via_cut_z[mid_k]) if len(via_cut_z) else 0.0

    row: dict[str, Any] = dict(
        refinement=refinement,
        cells=int(n_grid),
        total_nodes=int(n_total),
        via_nodes=int(n_total - n_grid),
        shape_zyx=list(shape),
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        h_mm=math.sqrt(dx_mm * dy_mm),
        layer_cells_z=repeats.tolist(),
        input_w=float(total_power_w),
        top_out_w=float(out_top.sum()),
        top_conv_w=top_conv_w,
        top_rad_w=top_rad_w,
        bottom_out_w=float(out_bot.sum()),
        bottom_conv_w=bot_conv_w,
        bottom_rad_w=bot_rad_w,
        lateral_out_w=float(lat_out_z.sum()),
        lateral_out_per_z_w=lat_out_z.tolist(),
        source_surface_c=ambient_c + src_rise_mean,
        peak_top_surface_c=ambient_c + float(np.max(top_rise_surf)),
        peak_temp_c=ambient_c
        + float(max(np.max(t_grid), np.max(top_rise_surf), np.max(bot_rise_surf))),
        source_to_ambient_k_w=src_rise_mean / max(total_power_w, 1.0e-30),
        via_heat_w=via_heat_mid_w,
        pad_temperatures_c=pad_temps,
        downward_cut_w=cuts.tolist(),
        z_mean_c=(ambient_c + t_grid.mean(axis=(1, 2))).tolist(),
        solver_used=solver_used,
        radiation_iterations=rad_iters,
        energy_rel=energy_rel,
        cut_rel=cut_rel,
        residual_l1_rel=residual_l1_rel,
    )
    if fields:
        row["fields"] = dict(
            x_edges_mm=ex.tolist(),
            y_edges_mm=ey.tolist(),
            z_edges_mm=(z_top_offset_mm + z_edges_rel_mm).tolist(),
            temperature_c=(ambient_c + t_grid).tolist(),
            top_c=(ambient_c + top_rise_surf).tolist(),
            bottom_c=(ambient_c + bot_rise_surf).tolist(),
            source_w=q_inj_grid[0].tolist(),
            top_out_w=out_top.tolist(),
            bottom_out_w=out_bot.tolist(),
            internal_w={key: f.tolist() for key, f in zip(("z", "y", "x"), flux_axes, strict=True)},
            copper_fraction=cu_fill_2d.tolist(),
        )
    return row


def board_roi_thermal_3d(
    board: BoardGeometry,
    *,
    refdes: str | None = None,
    pins: Sequence[str] | None = None,
    bounds_mm: tuple[float, float, float, float] | None = None,
    side_mm: float = 6.0,
    power_w: float = 0.5,
    pad_powers_w: Mapping[str, float] | None = None,
    pad_source_geometries: Mapping[str, Any] | None = None,
    source_mm: Any = None,
    cooling: SurfaceCooling | None = None,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    bottom_isothermal: bool = False,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    lateral_bc: Literal["adiabatic", "robin_25d", "dirichlet_25d"] = "robin_25d",
    global_result: Thermal25DResult | None = None,
    global_dx_mm: float = 0.5,
    levels: Sequence[int] = (1, 2, 3),
    nx_base: int = 12,
    max_cells: int = 150_000,
    nominal_copper_385: bool = False,
    assume_nominal_materials: bool = False,
    include_vias: bool = True,
    fields: bool = False,
) -> dict[str, Any]:
    """Multilayer, thermal-via-aware 3D steady FVM ROI solver with 2.5D global-local coupling."""
    if (
        type(fields) is not bool
        or type(include_vias) is not bool
        or type(include_radiation) is not bool
    ):
        raise ValueError("fields, include_vias, and include_radiation must be boolean")
    if lateral_bc not in {"adiabatic", "robin_25d", "dirichlet_25d"}:
        raise ValueError(f"Unsupported lateral_bc {lateral_bc!r}")
    if not isinstance(levels, (tuple, list)) or not levels:
        raise ValueError("levels must be a non-empty increasing sequence of positive integers")
    clean_levels = tuple(int(n) for n in levels)
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in levels) or tuple(
        sorted(set(clean_levels))
    ) != clean_levels:
        raise ValueError("levels must be strictly increasing positive integers")
    if isinstance(nx_base, bool) or not isinstance(nx_base, int) or nx_base < 4:
        raise ValueError("nx_base must be an integer >= 4")
    if (
        isinstance(max_cells, bool)
        or not isinstance(max_cells, int)
        or not 100 <= max_cells <= 200_000
    ):
        raise ValueError("max_cells must be an integer in 100..200000")

    if cooling is not None:
        if not isinstance(cooling, SurfaceCooling):
            raise ValueError("cooling must be SurfaceCooling")
        ambient_c = float(cooling.ambient_c)
        top_h_w_m2k = float(cooling.top_h_w_m2k)
        bottom_h_w_m2k = float(cooling.bottom_h_w_m2k)
        bottom_isothermal = bool(cooling.bottom_isothermal)

    ambient_c = validate_temperature_c(ambient_c, min_c=-100.0, max_c=300.0, name="ambient_c")
    _number(top_h_w_m2k, 0.0, 1.0e6, "top_h_w_m2k")
    _number(bottom_h_w_m2k, 0.0, 1.0e6, "bottom_h_w_m2k")
    _number(emissivity, 0.0, 1.0, "emissivity")
    if bottom_isothermal and bottom_h_w_m2k != 0.0:
        raise ValueError("Cannot combine bottom_isothermal=True with nonzero bottom_h_w_m2k")
    has_rad_sink = include_radiation and emissivity > 0.0
    if (
        not bottom_isothermal
        and top_h_w_m2k == 0.0
        and bottom_h_w_m2k == 0.0
        and not has_rad_sink
        and lateral_bc == "adiabatic"
    ):
        raise ValueError("Insulated domain has no steady heat sink")

    slabs, cu_names, z_top_offset_mm, r_coat_top, r_coat_bot, material_basis = _prepare_roi_stackup(
        board,
        ambient_c=ambient_c,
        assume_nominal_materials=assume_nominal_materials,
        nominal_copper_385=nominal_copper_385,
    )
    cu_name_set = set(cu_names)

    # Resolve heat sources (component multi-pad / EPAD or explicit source_mm geometry).
    pad_sources: list[_PadHeatSource] = []
    if refdes is not None:
        comp_pads = [
            p
            for p in board.pads
            if p.refdes == refdes and p.is_conductive and not p.is_placeholder
        ]
        if not comp_pads:
            raise ValueError(f"No conductive pads found for component {refdes!r}")
        if pins is not None:
            pin_set = set(pins)
            comp_pads = [p for p in comp_pads if p.pin in pin_set]
            missing_pins = pin_set - {p.pin for p in comp_pads}
            if missing_pins:
                raise ValueError(f"Missing pins {sorted(missing_pins)} on {refdes!r}")
        elif pad_powers_w is not None:
            pin_set = set(pad_powers_w)
            comp_pads = [p for p in comp_pads if p.pin in pin_set]
            missing_pins = pin_set - {p.pin for p in comp_pads}
            if missing_pins:
                raise ValueError(
                    f"pad_powers_w references unknown pins {sorted(missing_pins)} on {refdes!r}"
                )

        if pad_powers_w is not None:
            for pin_k, pw in pad_powers_w.items():
                if (
                    isinstance(pw, bool)
                    or not isinstance(pw, (int, float))
                    or not math.isfinite(float(pw))
                    or float(pw) < 0.0
                ):
                    raise ValueError(f"Invalid power for pin {pin_k!r}: {pw}")
            if sum(float(v) for v in pad_powers_w.values()) <= 0.0:
                raise ValueError("Total pad_powers_w must be positive")
        else:
            validate_positive_finite(power_w, "power_w")

        geoms = [
            pad_source_geometries[p.pin]
            if (pad_source_geometries is not None and p.pin in pad_source_geometries)
            else _pad_geometry_mm(p)
            for p in comp_pads
        ]
        areas = [float(g.area) for g in geoms]
        tot_area = sum(areas)
        if tot_area <= 0.0:
            raise ValueError(f"Selected pads on {refdes!r} have zero area")

        for p, g, area_p in zip(comp_pads, geoms, areas, strict=True):
            layer_name = p.layer if p.layer in cu_name_set else cu_names[0]
            pw = (
                float(pad_powers_w[p.pin])
                if pad_powers_w is not None
                else float(power_w) * (area_p / tot_area)
            )
            if pw > 0.0:
                pad_sources.append(
                    _PadHeatSource(pin=str(p.pin), layer=layer_name, geometry=g, power_w=pw)
                )
        if not pad_sources:
            raise ValueError(f"No positive-power pads selected on {refdes!r}")
    elif source_mm is not None:
        validate_positive_finite(power_w, "power_w")
        if isinstance(source_mm, (shapely.Polygon, shapely.MultiPolygon)):
            geom = source_mm
        elif isinstance(source_mm, tuple) and len(source_mm) == 4:
            cx, cy, sw, sh = (float(v) for v in source_mm)
            geom = shapely.box(cx - 0.5 * sw, cy - 0.5 * sh, cx + 0.5 * sw, cy + 0.5 * sh)
        else:
            raise ValueError(
                "source_mm must be a Shapely Polygon/MultiPolygon or (cx, cy, w, h) tuple"
            )
        if not geom.is_valid or geom.area <= 1.0e-10:
            raise ValueError("source_mm must be valid with positive area")
        pad_sources.append(
            _PadHeatSource(pin="SOURCE", layer=cu_names[0], geometry=geom, power_w=float(power_w))
        )
    else:
        raise ValueError("Specify either refdes or source_mm")

    # Determine ROI bounds in mm.
    board_dom = board_thermal_domain(board)
    if bounds_mm is None:
        validate_positive_finite(side_mm, "side_mm")
        _number(side_mm, 0.05, 200.0, "side_mm")
        union_src = shapely.union_all([s.geometry for s in pad_sources])
        cx, cy = union_src.centroid.x, union_src.centroid.y
        half_s = 0.5 * float(side_mm)
        x0, y0, x1, y1 = cx - half_s, cy - half_s, cx + half_s, cy + half_s
        if board_dom is not None:
            bx0, by0, bx1, by1 = board_dom.bounds
            if (x1 - x0) <= (bx1 - bx0) + 1e-9:
                if x0 < bx0:
                    x1 += bx0 - x0
                    x0 = bx0
                if x1 > bx1:
                    x0 -= x1 - bx1
                    x1 = bx1
            if (y1 - y0) <= (by1 - by0) + 1e-9:
                if y0 < by0:
                    y1 += by0 - y0
                    y0 = by0
                if y1 > by1:
                    y0 -= y1 - by1
                    y1 = by1
        bounds_mm = (float(x0), float(y0), float(x1), float(y1))
    else:
        if len(bounds_mm) != 4:
            raise ValueError("bounds_mm must be (x0, y0, x1, y1)")
        x0, y0, x1, y1 = (float(v) for v in bounds_mm)
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
            raise ValueError("Invalid bounds_mm")
        bounds_mm = (x0, y0, x1, y1)

    roi_box = shapely.box(*bounds_mm)
    if board_dom is not None and not board_dom.buffer(1.0e-6).covers(roi_box):
        raise ValueError("ROI bounds must fit inside the board outline")

    vias = _extract_roi_vias(board, cu_name_set) if include_vias else []

    # Prepare or reuse global 2.5D thermal solution for lateral boundary coupling.
    res25: Thermal25DResult | None = global_result
    if lateral_bc != "adiabatic":
        if res25 is not None:
            if not isinstance(res25, Thermal25DResult):
                raise ValueError("global_result must be a Thermal25DResult")
            if abs(float(res25.ambient_temp_c) - ambient_c) > 1.0e-3:
                raise ValueError(
                    f"global_result ambient_temp_c={res25.ambient_temp_c} does not match "
                    f"ROI ambient_c={ambient_c}"
                )
        else:
            validate_positive_finite(global_dx_mm, "global_dx_mm")
            dom_bbox = board_dom.bounds if board_dom is not None else board.bounding_box_mm()
            if dom_bbox is None:
                dom_bbox = bounds_mm
            gx0, gy0, gx1, gy1 = dom_bbox
            g_nx = max(8, int(math.ceil((gx1 - gx0) / global_dx_mm)))
            g_ny = max(8, int(math.ceil((gy1 - gy0) / global_dx_mm)))
            g_dx = (gx1 - gx0) / g_nx
            g_dy = (gy1 - gy0) / g_ny
            g_xc = gx0 + (np.arange(g_nx) + 0.5) * g_dx
            g_yc = gy0 + (np.arange(g_ny) + 0.5) * g_dy
            g_fill = compute_board_thermal_copper_fill(board, cu_names, g_xc, g_yc, g_dx, g_dy)
            g_a_board, g_edge = compute_board_outline_and_edge(board, g_xc, g_yc, g_dx, g_dy)

            cu_slabs = [sl for sl in slabs if sl.kind == "copper"]
            z_cursor = z_top_offset_mm
            cu_z_list = []
            for sl in slabs:
                if sl.kind == "copper":
                    cu_z_list.append(z_cursor + 0.5 * sl.thickness_mm)
                z_cursor += sl.thickness_mm
            diel_slabs = [sl for sl in slabs if sl.kind == "dielectric"]
            k_diel_xy_mean = (
                float(np.mean([sl.k_xy_w_mk for sl in diel_slabs])) if diel_slabs else 0.8
            )
            k_diel_z_mean = (
                float(np.mean([sl.k_z_w_mk for sl in diel_slabs])) if diel_slabs else 0.3
            )
            k_cu_mean = float(np.mean([sl.k_xy_w_mk for sl in cu_slabs]))

            g_layers = [
                ThermalLayerSpec(
                    name=sl.name,
                    copper_thickness_m=sl.thickness_mm * 1.0e-3,
                    copper_fill=g_fill[idx_c],
                    z_mm=cu_z_list[idx_c],
                    k_cu_w_per_mk=sl.k_xy_w_mk,
                    k_diel_xy_w_per_mk=k_diel_xy_mean,
                    k_diel_z_w_per_mk=k_diel_z_mean,
                )
                for idx_c, sl in enumerate(cu_slabs)
            ]
            g_sources = [
                HeatSourceSpec(
                    name=f"{refdes or 'ROI'}.{src.pin}",
                    layer=src.layer,
                    region=src.geometry.bounds,
                    contact_wkb_hex=src.geometry.wkb_hex,
                    power_w=src.power_w,
                )
                for src in pad_sources
            ]
            g_mats = ThermalMaterialProps(
                k_cu_w_per_mk=k_cu_mean,
                k_fr4_xy_w_per_mk=k_diel_xy_mean,
                k_fr4_z_w_per_mk=k_diel_z_mean,
                h_conv_top_w_per_m2k=top_h_w_m2k,
                h_conv_bottom_w_per_m2k=1.0e5 if bottom_isothermal else bottom_h_w_m2k,
                emissivity=emissivity,
                include_radiation=include_radiation,
                coating_top_m2k_per_w=r_coat_top,
                coating_bottom_m2k_per_w=r_coat_bot,
            )
            g_vias = extract_board_thermal_vias(board) if include_vias else []
            res25 = solve_thermal_25d(
                g_layers,
                g_xc,
                g_yc,
                g_dx,
                g_dy,
                heat_sources=g_sources,
                thermal_vias=g_vias,
                ambient_temp_c=ambient_c,
                materials=g_mats,
                default_board_thickness_mm=sum(sl.thickness_mm for sl in slabs),
                board_area_fraction=g_a_board,
                edge_perimeter_m=g_edge,
            )

    runs: list[dict[str, Any]] = []
    for n in clean_levels:
        row = _solve_roi_level(
            board=board,
            bounds_mm=bounds_mm,
            slabs=slabs,
            cu_names=cu_names,
            z_top_offset_mm=z_top_offset_mm,
            r_coat_top=r_coat_top,
            r_coat_bot=r_coat_bot,
            vias=vias,
            sources=pad_sources,
            ambient_c=ambient_c,
            top_h_w_m2k=top_h_w_m2k,
            bottom_h_w_m2k=bottom_h_w_m2k,
            bottom_isothermal=bottom_isothermal,
            emissivity=emissivity,
            include_radiation=include_radiation,
            lateral_bc=lateral_bc,
            global_result=res25,
            board_domain=board_dom,
            refinement=n,
            nx_base=nx_base,
            max_cells=max_cells,
            fields=fields and (n == clean_levels[-1]),
        )
        runs.append(row)

    # Multi-level convergence analysis via multiphysics_core.convergence.
    convergence_report: dict[str, Any] | None = None
    if len(runs) >= 2:
        spacings = [r["h_mm"] for r in runs]
        convergence_report = {
            metric: evaluate_refinement_series(
                spacings, [r[metric] for r in runs], expected_order=2.0
            ).to_dict()
            for metric in ("source_surface_c", "peak_temp_c", "source_to_ambient_k_w")
        }

    finest = runs[-1]
    vias_modeled_count = len(
        [
            v
            for v in vias
            if roi_box.intersects(
                shapely.Point(v.x_mm, v.y_mm).buffer(0.5 * max(v.pad_mm, v.drill_mm))
            )
        ]
    )
    audit = ConservationAudit(
        checked=True,
        passed=True,
        energy_rel_error=float(finest["energy_rel"]),
        max_interior_residual=float(finest["residual_l1_rel"]),
        tolerance=1.0e-6,
        notes=(
            f"cut_rel={finest['cut_rel']:.3e}",
            f"lateral_bc={lateral_bc}",
            f"vias_modeled={vias_modeled_count}",
        ),
    )

    conv_src = convergence_report["source_surface_c"] if convergence_report else None
    is_verified = bool(
        material_basis == "design_verified"
        and len(runs) >= 3
        and conv_src is not None
        and conv_src["converged"]
        and conv_src["gci_rel"] is not None
        and conv_src["gci_rel"] < 0.05
    )

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "3D_Anisotropic_Steady_FVM_Multilayer_Via_Robin25D"
            if lateral_bc != "adiabatic"
            else "3D_Anisotropic_Steady_FVM_Multilayer_Via"
        ),
        material_basis=material_basis,
        validity_bounds=(
            f"Supports 2..12+ copper layers ({len(slabs)} slabs, up to {max_cells} cells)",
            "Sub-cell radial spreading thermal resistance correction for thermal vias",
            f"Lateral boundary condition: {lateral_bc}",
            "Steady-state board/pad surface conduction and convection/radiation",
        ),
        failure_conditions=(
            "Transient thermal spikes or pulsed heating",
            "Internal package die/junction temperature without external 2R network",
            "Unresolved sub-cell copper gaps bridging adjacent traces inside one cell",
        ),
        confidence_level="verified" if is_verified else "screen_only",
        conservation=audit,
    ).to_dict()

    global_summary: dict[str, Any] | None = None
    if res25 is not None:
        mask_x = (res25.x_coords_mm >= bounds_mm[0]) & (res25.x_coords_mm <= bounds_mm[2])
        mask_y = (res25.y_coords_mm >= bounds_mm[1]) & (res25.y_coords_mm <= bounds_mm[3])
        if np.any(mask_x) and np.any(mask_y):
            roi_25d = res25.temperature_c[:, mask_y, :][:, :, mask_x]
            roi_25d_peak = float(np.max(roi_25d))
            roi_25d_mean = float(np.mean(roi_25d))
        else:
            roi_25d_peak = float(res25.peak_temp_c)
            roi_25d_mean = float(res25.mean_temp_c)
        global_summary = {
            "global_peak_temp_c": float(res25.peak_temp_c),
            "roi_25d_peak_c": roi_25d_peak,
            "roi_25d_mean_c": roi_25d_mean,
            "dx_mm": float(res25.dx_mm),
            "dy_mm": float(res25.dy_mm),
        }

    return dict(
        refdes=refdes,
        pins=[s.pin for s in pad_sources],
        bounds_mm=list(bounds_mm),
        lateral_bc=lateral_bc,
        include_radiation=include_radiation,
        emissivity=float(emissivity),
        copper_layers=list(cu_names),
        slab_count=len(slabs),
        thickness_mm=[sl.thickness_mm for sl in slabs],
        vias_in_roi=len(
            [
                v
                for v in vias
                if roi_box.intersects(
                    shapely.Point(v.x_mm, v.y_mm).buffer(0.5 * max(v.pad_mm, v.drill_mm))
                )
            ]
        ),
        via_heat_w=finest["via_heat_w"],
        pad_temperatures_c=finest["pad_temperatures_c"],
        source_surface_c=finest["source_surface_c"],
        peak_temp_c=finest["peak_temp_c"],
        source_to_ambient_k_w=finest["source_to_ambient_k_w"],
        global_25d_summary=global_summary,
        levels=runs,
        convergence=convergence_report,
        provenance=provenance,
    )


# ---------------------------------------------------------------------------
# 3D Transient Thermal Conduction (Coupons & Multilayer Via-Aware ROIs)
# ---------------------------------------------------------------------------


def _transient_power_scale(
    t_s: float,
    *,
    waveform: str,
    heat_s: float | None,
    period_s: float | None,
    duty_cycle: float | None,
) -> float:
    if waveform == "step":
        return 1.0
    if waveform == "pulse":
        if heat_s is None:
            return 1.0
        return 1.0 if t_s < heat_s - 1.0e-12 else 0.0
    if waveform == "pwm":
        if period_s is None or duty_cycle is None:
            return 1.0
        if duty_cycle >= 1.0 - 1.0e-12:
            return 1.0
        phase = (t_s % period_s) / period_s
        return 1.0 if phase < duty_cycle - 1.0e-12 else 0.0
    raise ValueError(f"Unsupported transient waveform {waveform!r}")


def _build_transient_time_steps(
    *,
    duration_s: float,
    dt_s: float,
    waveform: str,
    heat_s: float | None,
    period_s: float | None,
    duty_cycle: float | None,
) -> tuple[np.ndarray, list[tuple[float, float, float]]]:
    """Return time grid and list of (t0, t1, power_scale_on_interval) sub-intervals."""
    validate_positive_finite(duration_s, "duration_s")
    validate_positive_finite(dt_s, "dt_s")
    if waveform not in ("step", "pulse", "pwm"):
        raise ValueError("waveform must be 'step', 'pulse', or 'pwm'")
    n_steps = int(math.ceil(duration_s / dt_s))
    if n_steps > 2000:
        raise ValueError(f"Transient step count {n_steps} exceeds limit 2000")

    edges = [0.0]
    if waveform == "pulse" and heat_s is not None and 0.0 < heat_s < duration_s:
        edges.append(float(heat_s))
    elif waveform == "pwm":
        if (
            period_s is None
            or period_s <= 0.0
            or duty_cycle is None
            or not 0.0 <= duty_cycle <= 1.0
        ):
            raise ValueError("pwm waveform requires period_s > 0 and 0 <= duty_cycle <= 1")
        if 0.0 < duty_cycle < 1.0:
            k = 0
            while k * period_s < duration_s:
                t_on = k * period_s
                t_off = t_on + duty_cycle * period_s
                if 0.0 < t_on < duration_s:
                    edges.append(t_on)
                if 0.0 < t_off < duration_s:
                    edges.append(t_off)
                k += 1

    # Add uniform time grid points while preserving exact discontinuity knots.
    raw = sorted({*edges, *[min(i * dt_s, duration_s) for i in range(1, n_steps + 1)], duration_s})
    times: list[float] = [raw[0]]
    for tv in raw[1:]:
        if tv - times[-1] > 1.0e-12:
            times.append(tv)
    t_arr = np.asarray(times, dtype=np.float64)
    intervals: list[tuple[float, float, float]] = []
    for i in range(len(t_arr) - 1):
        t0, t1 = float(t_arr[i]), float(t_arr[i + 1])
        t_mid = 0.5 * (t0 + t1)
        scale = _transient_power_scale(
            t_mid,
            waveform=waveform,
            heat_s=heat_s,
            period_s=period_s,
            duty_cycle=duty_cycle,
        )
        intervals.append((t0, t1, scale))
    return t_arr, intervals


def solve_coupon_transient(
    *,
    bounds_mm: tuple[float, float, float, float],
    layers: tuple[Slab, ...],
    source_mm: Any,
    power_w: float,
    cooling: SurfaceCooling,
    refinement: int = 1,
    rho_cp_j_m3k: tuple[float, ...] | None = None,
    duration_s: float = 1.0,
    dt_s: float = 0.05,
    time_scheme: Literal["crank_nicolson", "backward_euler"] = "crank_nicolson",
    waveform: Literal["step", "pulse", "pwm"] = "step",
    heat_s: float | None = None,
    period_s: float | None = None,
    duty_cycle: float | None = None,
    initial_temp_offset_c: np.ndarray | None = None,
    time_step_check: bool = False,
) -> dict[str, Any]:
    """Solve 3D anisotropic transient conduction C dT/dt + G T = P(t) on a coupon."""
    if time_scheme not in ("crank_nicolson", "backward_euler"):
        raise ValueError("time_scheme must be 'crank_nicolson' or 'backward_euler'")
    if type(time_step_check) is not bool:
        raise ValueError("time_step_check must be boolean")

    grid = _grid(bounds_mm, layers, source_mm, power_w, cooling, refinement)
    ex, ey, repeats, weights = grid
    dx, dy = (ex[1] - ex[0]) * 1.0e-3, (ey[1] - ey[0]) * 1.0e-3
    area = dx * dy
    layer_id = np.repeat(np.arange(len(layers)), repeats)
    dz_1d = np.repeat(np.array([s.thickness_mm * 1.0e-3 for s in layers]) / repeats, repeats)
    dz = dz_1d[:, None, None]
    shape = (len(layer_id), *weights.shape)
    ids = np.arange(math.prod(shape), dtype=np.int64).reshape(shape)
    n_dof = ids.size

    if rho_cp_j_m3k is not None:
        if len(rho_cp_j_m3k) != len(layers):
            raise ValueError("rho_cp_j_m3k length must match len(layers)")
        layer_rcp = np.asarray(rho_cp_j_m3k, dtype=np.float64)
        if not np.all(np.isfinite(layer_rcp)) or np.any(layer_rcp <= 0.0):
            raise ValueError("rho_cp_j_m3k entries must be positive finite")
    else:
        layer_rcp = np.asarray(
            [
                CU_RHO_CP_20C if s.k_xy_w_mk > 20.0 else FR4_RHO_CP
                for s in layers
            ],
            dtype=np.float64,
        )

    c_vec = (layer_rcp[layer_id][:, None, None] * dz * area).ravel()
    if c_vec.size != n_dof:
        c_vec = np.broadcast_to(
            layer_rcp[layer_id][:, None, None] * dz * area, shape
        ).ravel().copy()

    # Build conduction + surface film matrix G.
    xy = np.broadcast_to(
        np.array([s.k_xy_w_mk for s in layers], dtype=np.float64)[layer_id][:, None, None], shape
    )
    kz = np.broadcast_to(
        np.array([s.k_z_w_mk for s in layers], dtype=np.float64)[layer_id][:, None, None], shape
    )
    half = (dz / (2.0 * area * kz), dy / (2.0 * dx * dz * xy), dx / (2.0 * dy * dz * xy))
    edges_u: list[np.ndarray] = []
    edges_v: list[np.ndarray] = []
    edges_g: list[np.ndarray] = []
    for axis, res in enumerate(half):
        nodes = np.moveaxis(ids, axis, 0)
        half_r = np.moveaxis(res, axis, 0)
        g_ax = (1.0 / (half_r[:-1] + half_r[1:])).ravel()
        edges_u.append(nodes[:-1].ravel())
        edges_v.append(nodes[1:].ravel())
        edges_g.append(g_ax)
    eu = np.concatenate(edges_u)
    ev = np.concatenate(edges_v)
    eg = np.concatenate(edges_g)
    g_mat = coo_matrix(
        (np.r_[eg, eg, -eg, -eg], (np.r_[eu, ev, eu, ev], np.r_[eu, ev, ev, eu])),
        shape=(n_dof, n_dof),
    ).tocsr()

    top = area * cooling.top_h_w_m2k
    bottom = area * cooling.bottom_h_w_m2k
    rt, rb = half[0][0], half[0][-1]
    gt = top / (1.0 + top * rt)
    gb = 1.0 / rb if cooling.bottom_isothermal else bottom / (1.0 + bottom * rb)
    diag = g_mat.diagonal().copy().reshape(shape)
    diag[0] += gt
    diag[-1] += gb
    g_mat.setdiag(diag.ravel())
    c_diag = coo_matrix((c_vec, (np.arange(n_dof), np.arange(n_dof))), shape=(n_dof, n_dof)).tocsc()
    g_csc = g_mat.tocsc()

    p_unit = np.zeros(shape, dtype=np.float64)
    p_unit[0] = (weights * power_w) / (1.0 + top * rt)
    p_unit_flat = p_unit.ravel()
    q_direct_top = weights * power_w * (top * rt / (1.0 + top * rt))

    if initial_temp_offset_c is not None:
        t0 = np.asarray(initial_temp_offset_c, dtype=np.float64).reshape(n_dof).copy()
        if not np.all(np.isfinite(t0)):
            raise ValueError("initial_temp_offset_c must be finite")
    else:
        t0 = np.zeros(n_dof, dtype=np.float64)

    def _run_scheme(use_dt: float) -> dict[str, Any]:
        t_arr, intervals = _build_transient_time_steps(
            duration_s=duration_s,
            dt_s=use_dt,
            waveform=waveform,
            heat_s=heat_s,
            period_s=period_s,
            duty_cycle=duty_cycle,
        )
        lu_cache: dict[tuple[float, float], Any] = {}

        def _factor(step_dt: float, theta: float) -> Any:
            key = (round(step_dt, 14), theta)
            if key not in lu_cache:
                lu_cache[key] = splu((c_diag / step_dt) + theta * g_csc)
            return lu_cache[key]

        t_vec = t0.copy()
        e_in = 0.0
        e_out = 0.0
        e_init = float(np.dot(c_vec, t_vec))
        peak_series = [cooling.ambient_c + float(np.max(t_vec))]
        src_series: list[float] = []
        s0 = intervals[0][2] if intervals else 0.0
        top_surf0 = (t_vec.reshape(shape)[0] + s0 * weights * power_w * rt) / (1.0 + top * rt)
        src_series.append(cooling.ambient_c + float(np.sum(top_surf0 * weights)))

        prev_scale: float | None = None
        for idx, (ta, tb, sc) in enumerate(intervals):
            h_dt = tb - ta
            is_disc = prev_scale is None or abs(sc - prev_scale) > 1.0e-12
            prev_scale = sc
            p_vec = sc * p_unit_flat
            q_dir_sum = sc * float(np.sum(q_direct_top))

            if time_scheme == "backward_euler":
                sub_steps = [(h_dt, 1.0)]
            elif is_disc and idx < len(intervals):
                # Rannacher 2-half-step Backward Euler smoothing across discontinuities.
                sub_steps = [(0.5 * h_dt, 1.0), (0.5 * h_dt, 1.0)]
            else:
                sub_steps = [(h_dt, 0.5)]

            for sdt, theta in sub_steps:
                t_old = t_vec
                lu = _factor(sdt, theta)
                if theta == 1.0:
                    rhs = (c_vec / sdt) * t_old + p_vec
                    t_vec = lu.solve(rhs)
                    out_step = (
                        float(np.sum(gt * t_vec.reshape(shape)[0]))
                        + float(np.sum(gb * t_vec.reshape(shape)[-1]))
                        + q_dir_sum
                    )
                else:
                    rhs = (c_vec / sdt) * t_old - (1.0 - theta) * (g_csc @ t_old) + p_vec
                    t_vec = lu.solve(rhs)
                    out_old = (
                        float(np.sum(gt * t_old.reshape(shape)[0]))
                        + float(np.sum(gb * t_old.reshape(shape)[-1]))
                        + q_dir_sum
                    )
                    out_new = (
                        float(np.sum(gt * t_vec.reshape(shape)[0]))
                        + float(np.sum(gb * t_vec.reshape(shape)[-1]))
                        + q_dir_sum
                    )
                    out_step = (1.0 - theta) * out_old + theta * out_new
                e_in += sc * power_w * sdt
                e_out += out_step * sdt

            t_grid = t_vec.reshape(shape)
            top_surf = (t_grid[0] + sc * weights * power_w * rt) / (1.0 + top * rt)
            peak_series.append(
                cooling.ambient_c + float(max(np.max(t_grid), np.max(top_surf)))
            )
            src_series.append(cooling.ambient_c + float(np.sum(top_surf * weights)))

        e_stored = float(np.dot(c_vec, t_vec)) - e_init
        e_ref = max(abs(e_in), abs(e_init), abs(e_out), 1.0e-12)
        e_err = abs(e_in - e_stored - e_out) / e_ref
        return {
            "times_s": t_arr.tolist(),
            "peak_temp_c_series": peak_series,
            "source_surface_c_series": src_series,
            "final_temp_c": (cooling.ambient_c + t_vec.reshape(shape)).tolist(),
            "final_peak_c": peak_series[-1],
            "final_source_surface_c": src_series[-1],
            "energy_input_j": float(e_in),
            "energy_stored_j": float(e_stored),
            "energy_rejected_j": float(e_out),
            "energy_rel": float(e_err),
            "n_steps": len(intervals),
        }

    main = _run_scheme(dt_s)
    ts_conv: dict[str, Any] | None = None
    if time_step_check:
        dts = [dt_s, 0.5 * dt_s, 0.25 * dt_s]
        vals = [main["final_source_surface_c"]]
        for sub_dt in dts[1:]:
            vals.append(_run_scheme(sub_dt)["final_source_surface_c"])
        ts_conv = evaluate_refinement_series(
            dts, vals, expected_order=2.0 if time_scheme == "crank_nicolson" else 1.0
        ).to_dict()

    audit = ConservationAudit(
        checked=True,
        passed=main["energy_rel"] < 1.0e-4,
        energy_rel_error=main["energy_rel"],
        tolerance=1.0e-4,
        notes=(f"scheme={time_scheme}", f"waveform={waveform}"),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Anisotropic_Transient_FVM_Coupon",
        material_basis="user_override",
        validity_bounds=(
            f"time_scheme={time_scheme}, waveform={waveform}",
            "Adiabatic lateral cut planes; linear surface convection",
            "Rannacher smoothing across discontinuities for Crank-Nicolson",
        ),
        failure_conditions=(
            "Temperature-dependent conductivity or surface radiation excluded",
            "Lateral heat spreading past coupon bounds not modeled",
        ),
        confidence_level="verified" if audit.passed else "unverified",
        conservation=audit,
    ).to_dict()
    return {
        **main,
        "refinement": refinement,
        "time_scheme": time_scheme,
        "waveform": waveform,
        "dt_s": float(dt_s),
        "duration_s": float(duration_s),
        "time_step_check": ts_conv,
        "provenance": provenance,
    }


def board_roi_thermal_3d_transient(
    board: BoardGeometry,
    *,
    refdes: str | None = None,
    pins: Sequence[str] | None = None,
    bounds_mm: tuple[float, float, float, float] | None = None,
    side_mm: float = 6.0,
    power_w: float = 0.5,
    pad_powers_w: Mapping[str, float] | None = None,
    pad_source_geometries: Mapping[str, Any] | None = None,
    source_mm: Any = None,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    bottom_isothermal: bool = False,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    lateral_bc: Literal["adiabatic", "robin_25d", "dirichlet_25d"] = "robin_25d",
    lateral_coupling: Literal["transient_25d", "steady_scaled_25d"] = "transient_25d",
    global_result: Thermal25DResult | None = None,
    global_dx_mm: float = 0.5,
    refinement: int = 1,
    nx_base: int = 12,
    max_cells: int = 80_000,
    nominal_copper_385: bool = False,
    assume_nominal_materials: bool = False,
    include_vias: bool = True,
    duration_s: float = 5.0,
    dt_s: float = 0.1,
    time_scheme: Literal["crank_nicolson", "backward_euler"] = "crank_nicolson",
    waveform: Literal["step", "pulse", "pwm"] = "step",
    heat_s: float | None = None,
    period_s: float | None = None,
    duty_cycle: float | None = None,
    time_step_check: bool = False,
) -> dict[str, Any]:
    """Multilayer, via-aware 3D transient FVM ROI solver with copper/FR-4/via heat capacity."""
    if time_scheme not in ("crank_nicolson", "backward_euler"):
        raise ValueError("time_scheme must be 'crank_nicolson' or 'backward_euler'")
    validate_temperature_c(ambient_c)
    validate_positive_finite(duration_s, "duration_s")
    validate_positive_finite(dt_s, "dt_s")
    if lateral_bc not in ("adiabatic", "robin_25d", "dirichlet_25d"):
        raise ValueError("lateral_bc must be 'adiabatic', 'robin_25d', or 'dirichlet_25d'")
    if lateral_coupling not in ("transient_25d", "steady_scaled_25d"):
        raise ValueError("lateral_coupling must be 'transient_25d' or 'steady_scaled_25d'")

    slabs, cu_names, z_top_offset_mm, r_coat_top, r_coat_bot, material_basis = _prepare_roi_stackup(
        board,
        ambient_c=ambient_c,
        assume_nominal_materials=assume_nominal_materials,
        nominal_copper_385=nominal_copper_385,
    )
    cu_name_set = set(cu_names)

    pad_sources: list[_PadHeatSource] = []
    if refdes is not None:
        comp_pads = [
            p
            for p in board.pads
            if p.refdes == refdes and p.is_conductive and not p.is_placeholder
        ]
        if not comp_pads:
            raise ValueError(f"No conductive pads found for component {refdes!r}")
        if pins is not None:
            comp_pads = [p for p in comp_pads if p.pin in set(pins)]
        elif pad_powers_w is not None:
            comp_pads = [p for p in comp_pads if p.pin in set(pad_powers_w)]
        if not comp_pads:
            raise ValueError(f"No matching pads selected on {refdes!r}")
        geoms = [
            pad_source_geometries[p.pin]
            if (pad_source_geometries is not None and p.pin in pad_source_geometries)
            else _pad_geometry_mm(p)
            for p in comp_pads
        ]
        tot_area = sum(float(g.area) for g in geoms)
        for p, g in zip(comp_pads, geoms, strict=True):
            pw = (
                float(pad_powers_w[p.pin])
                if pad_powers_w is not None
                else float(power_w) * (float(g.area) / tot_area)
            )
            if pw < 0.0:
                raise ValueError(f"Negative pad power {pw} for pin {p.pin!r}")
            if pw > 0.0 or pad_powers_w is not None:
                pad_sources.append(
                    _PadHeatSource(
                        pin=str(p.pin),
                        layer=p.layer if p.layer in cu_name_set else cu_names[0],
                        geometry=g,
                        power_w=pw,
                    )
                )
    elif source_mm is not None:
        if isinstance(source_mm, (shapely.Polygon, shapely.MultiPolygon)):
            geom = source_mm
        elif isinstance(source_mm, tuple) and len(source_mm) == 4:
            cx, cy, sw, sh = (float(v) for v in source_mm)
            geom = shapely.box(cx - 0.5 * sw, cy - 0.5 * sh, cx + 0.5 * sw, cy + 0.5 * sh)
        else:
            raise ValueError("Invalid source_mm")
        pad_sources.append(
            _PadHeatSource(pin="SOURCE", layer=cu_names[0], geometry=geom, power_w=float(power_w))
        )
    else:
        raise ValueError("Specify either refdes or source_mm")
    if not pad_sources or sum(s.power_w for s in pad_sources) <= 0.0:
        raise ValueError("No positive-power heat sources")

    board_dom = board_thermal_domain(board)
    if bounds_mm is None:
        union_src = shapely.union_all([s.geometry for s in pad_sources])
        cx, cy = union_src.centroid.x, union_src.centroid.y
        half_s = 0.5 * float(side_mm)
        x0, y0, x1, y1 = cx - half_s, cy - half_s, cx + half_s, cy + half_s
        if board_dom is not None:
            bx0, by0, bx1, by1 = board_dom.bounds
            if (x1 - x0) <= (bx1 - bx0) + 1.0e-9:
                if x0 < bx0:
                    x1 += bx0 - x0
                    x0 = bx0
                if x1 > bx1:
                    x0 -= x1 - bx1
                    x1 = bx1
            if (y1 - y0) <= (by1 - by0) + 1.0e-9:
                if y0 < by0:
                    y1 += by0 - y0
                    y0 = by0
                if y1 > by1:
                    y0 -= y1 - by1
                    y1 = by1
        bounds_mm = (float(x0), float(y0), float(x1), float(y1))
    x0, y0, x1, y1 = bounds_mm
    aspect = (y1 - y0) / (x1 - x0)
    nx = max(6, int(round(nx_base * refinement)))
    ny = max(6, int(round(nx_base * refinement * aspect)))
    repeats = _adaptive_z_repeats(slabs, refinement, nx, ny, max_cells)
    ex = np.linspace(x0, x1, nx + 1)
    ey = np.linspace(y0, y1, ny + 1)
    dx_mm, dy_mm = (x1 - x0) / nx, (y1 - y0) / ny
    dx, dy = dx_mm * 1.0e-3, dy_mm * 1.0e-3
    area = dx * dy
    xc = 0.5 * (ex[:-1] + ex[1:])
    yc = 0.5 * (ey[:-1] + ey[1:])

    vias = _extract_roi_vias(board, cu_name_set) if include_vias else []
    cu_fill_2d = np.clip(
        np.asarray(
            compute_board_thermal_copper_fill(board, cu_names, xc, yc, dx_mm, dy_mm),
            dtype=np.float64,
        ),
        0.0,
        1.0,
    )
    slab_id = np.repeat(np.arange(len(slabs)), repeats)
    nz = len(slab_id)
    dz_mm_1d = np.repeat(
        np.array([sl.thickness_mm for sl in slabs], dtype=np.float64) / repeats, repeats
    )
    dz = (dz_mm_1d * 1.0e-3)[:, None, None]
    shape = (nz, ny, nx)
    n_grid = nz * ny * nx
    ids = np.arange(n_grid, dtype=np.int64).reshape(shape)
    z_edges_rel_mm = np.r_[0.0, np.cumsum(dz_mm_1d)]
    z_c_mm = z_top_offset_mm + 0.5 * (z_edges_rel_mm[:-1] + z_edges_rel_mm[1:])

    cu_name_to_idx = {name: i for i, name in enumerate(cu_names)}
    cu_z_ranges: dict[int, tuple[int, int]] = {}
    for k in range(nz):
        c_idx = slabs[slab_id[k]].cu_index
        if c_idx is not None:
            cu_z_ranges[c_idx] = (
                (k, k) if c_idx not in cu_z_ranges else (cu_z_ranges[c_idx][0], k)
            )

    k_fr4_ref = fr4_properties()
    rcp_cu = copper_volumetric_heat_capacity(ambient_c)
    rcp_fr4 = FR4_RHO_CP
    kxy = np.empty(shape, dtype=np.float64)
    kz = np.empty(shape, dtype=np.float64)
    rcp_grid = np.empty(shape, dtype=np.float64)
    for k in range(nz):
        sl = slabs[slab_id[k]]
        if sl.kind == "copper" and sl.cu_index is not None:
            fill = cu_fill_2d[sl.cu_index]
            kxy[k] = k_fr4_ref.k_xy_w_per_mk + (sl.k_xy_w_mk - k_fr4_ref.k_xy_w_per_mk) * fill
            kz[k] = k_fr4_ref.k_z_w_per_mk + (sl.k_z_w_mk - k_fr4_ref.k_z_w_per_mk) * fill
            rcp_grid[k] = rcp_fr4 + (rcp_cu - rcp_fr4) * fill
        else:
            kxy[k] = sl.k_xy_w_mk
            kz[k] = sl.k_z_w_mk
            rcp_grid[k] = rcp_fr4

    half = (dz / (2.0 * area * kz), dy / (2.0 * dx * dz * kxy), dx / (2.0 * dy * dz * kxy))
    edge_u: list[np.ndarray] = []
    edge_v: list[np.ndarray] = []
    edge_g: list[np.ndarray] = []
    for axis, res in enumerate(half):
        nodes = np.moveaxis(ids, axis, 0)
        half_r = np.moveaxis(res, axis, 0)
        edge_u.append(nodes[:-1].ravel())
        edge_v.append(nodes[1:].ravel())
        edge_g.append((1.0 / (half_r[:-1] + half_r[1:])).ravel())

    # Thermal via chains (both conductance and barrel+fill heat capacity).
    k_cu_via = float(np.mean([sl.k_xy_w_mk for sl in slabs if sl.kind == "copper"]))
    h_cell_m = math.sqrt(area)
    r_cell_m = math.sqrt(area / math.pi)
    roi_box = shapely.box(x0, y0, x1, y1)
    next_node = n_grid
    via_c_list: list[float] = []
    via_u_list: list[np.ndarray] = []
    via_v_list: list[np.ndarray] = []
    via_g_list: list[np.ndarray] = []
    vias_modeled = 0
    for via in vias:
        r_drill_mm = 0.5 * via.drill_mm
        r_pad_mm = max(0.5 * via.pad_mm, r_drill_mm)
        pad_circle = shapely.Point(via.x_mm, via.y_mm).buffer(r_pad_mm, quad_segs=16)
        if not roi_box.intersects(pad_circle):
            continue
        c_lo = min(cu_name_to_idx[via.start_layer], cu_name_to_idx[via.end_layer])
        c_hi = max(cu_name_to_idx[via.start_layer], cu_name_to_idx[via.end_layer])
        k_lo, k_hi = cu_z_ranges[c_lo][0], cu_z_ranges[c_hi][1]
        if k_hi <= k_lo:
            continue
        vias_modeled += 1
        r_drill_m = mm_to_m(r_drill_mm)
        r_pad_m = mm_to_m(r_pad_mm)
        r_inner_m = max(r_drill_m - via.plating_m, 0.0)
        a_barrel = via_barrel_area_m2(2.0 * r_drill_m, via.plating_m)
        a_inner = math.pi * r_inner_m * r_inner_m
        ka_via = k_cu_via * a_barrel + max(via.fill_k_w_per_mk, 0.0) * a_inner
        rcp_a_via = rcp_cu * a_barrel + (rcp_fr4 if via.fill_k_w_per_mk > 0.0 else 0.0) * a_inner

        n_span = k_hi - k_lo + 1
        v_nodes = np.arange(next_node, next_node + n_span, dtype=np.int64)
        next_node += n_span
        jc = min(max(int(np.searchsorted(ex, via.x_mm) - 1), 0), nx - 1)
        jr = min(max(int(np.searchsorted(ey, via.y_mm) - 1), 0), ny - 1)
        for m in range(n_span):
            k_curr = k_lo + m
            dz_k = float(dz[k_curr, 0, 0])
            via_c_list.append(max(rcp_a_via * dz_k, 1.0e-12))
            if m + 1 < n_span:
                dz_pair = 0.5 * (dz_k + float(dz[k_curr + 1, 0, 0]))
                via_u_list.append(np.array([v_nodes[m]], dtype=np.int64))
                via_v_list.append(np.array([v_nodes[m + 1]], dtype=np.int64))
                via_g_list.append(np.array([ka_via / dz_pair], dtype=np.float64))
            sl = slabs[slab_id[k_curr]]
            k_eff = sl.k_xy_w_mk if sl.kind == "copper" else sl.k_xy_w_mk
            if sl.kind == "copper" and (
                sl.cu_index in (c_lo, c_hi) or cu_fill_2d[sl.cu_index, jr, jc] > 0.01
            ):
                if h_cell_m > r_drill_m and r_cell_m > r_pad_m:
                    r_sub = math.log(r_cell_m / r_pad_m) / (2.0 * math.pi * k_eff * dz_k)
                else:
                    r_sub = 0.5 * math.log(max(r_pad_m / r_drill_m, 1.2)) / (
                        2.0 * math.pi * k_eff * dz_k
                    )
                g_rad = 1.0 / max(r_sub, 1.0e-9)
            else:
                r_eff = max(r_cell_m, r_drill_m * 1.05)
                g_rad = 2.0 * math.pi * k_fr4_ref.k_xy_w_per_mk * dz_k / max(
                    math.log(r_eff / r_drill_m), 0.1
                )
            via_u_list.append(np.array([v_nodes[m]], dtype=np.int64))
            via_v_list.append(np.array([ids[k_curr, jr, jc]], dtype=np.int64))
            via_g_list.append(np.array([g_rad], dtype=np.float64))

    n_total = next_node
    c_grid = (rcp_grid * dz * area).ravel()
    c_vec = np.r_[c_grid, np.asarray(via_c_list, dtype=np.float64)] if via_c_list else c_grid

    all_u = np.concatenate([*edge_u, *via_u_list])
    all_v = np.concatenate([*edge_v, *via_v_list])
    all_g = np.concatenate([*edge_g, *via_g_list])
    g_mat = coo_matrix(
        (
            np.r_[all_g, all_g, -all_g, -all_g],
            (np.r_[all_u, all_v, all_u, all_v], np.r_[all_u, all_v, all_v, all_u]),
        ),
        shape=(n_total, n_total),
    ).tocsr()

    # Source injection.
    cells_2d = shapely.box(ex[None, :-1], ey[:-1, None], ex[None, 1:], ey[1:, None])
    q_inj_grid = np.zeros(shape, dtype=np.float64)
    pad_weight_records: list[tuple[str, int, np.ndarray, float]] = []
    total_power_w = 0.0
    for src in pad_sources:
        c_idx = cu_name_to_idx[src.layer]
        k_lo, k_hi = cu_z_ranges[c_idx]
        k_inj = k_hi if c_idx == len(cu_names) - 1 else k_lo
        ov = shapely.area(shapely.intersection(cells_2d, src.geometry))
        if float(ov.sum()) <= 1.0e-12:
            raise ValueError(f"Source pad {src.pin!r} does not overlap ROI")
        cu_w = ov * np.maximum(cu_fill_2d[c_idx], 1.0e-4)
        w_2d = cu_w / float(cu_w.sum())
        q_inj_grid[k_inj] += w_2d * src.power_w
        pad_weight_records.append((src.pin, k_inj, w_2d, src.power_w))
        total_power_w += src.power_w

    # Optional linearized radiation + convection at ambient reference.
    h_rad_0 = (
        float(linearized_radiation_h(ambient_c, ambient_c, emissivity))
        if (include_radiation and emissivity > 0.0)
        else 0.0
    )
    h_top_tot = top_h_w_m2k + h_rad_0
    h_top_eff = h_top_tot / (1.0 + r_coat_top * h_top_tot) if r_coat_top > 0.0 else h_top_tot
    h_bot_tot = bottom_h_w_m2k + h_rad_0
    h_bot_eff = h_bot_tot / (1.0 + r_coat_bot * h_bot_tot) if r_coat_bot > 0.0 else h_bot_tot

    rt, rb = half[0][0], half[0][-1]
    top_g = area * h_top_eff
    gt = top_g / (1.0 + top_g * rt)
    bot_g = area * h_bot_eff
    gb = 1.0 / rb if bottom_isothermal else bot_g / (1.0 + bot_g * rb)

    # Optional Robin/Dirichlet coupling to global 2.5D model (transient or steady-scaled).
    lat_diag = np.zeros(shape, dtype=np.float64)
    lat_terms: list[tuple[tuple[Any, ...], np.ndarray, np.ndarray]] = []
    lat_face_meta: list[
        tuple[tuple[Any, ...], np.ndarray, np.ndarray, np.ndarray]
    ] = []
    effective_lateral_coupling: str = "none"
    g_model_args: dict[str, Any] | None = None
    if lateral_bc != "adiabatic":
        use_transient_25d = lateral_coupling == "transient_25d" and global_result is None
        effective_lateral_coupling = (
            "transient_25d" if use_transient_25d else "steady_scaled_25d"
        )
        if global_result is None:
            dom_bbox = board_dom.bounds if board_dom is not None else bounds_mm
            gx0, gy0, gx1, gy1 = dom_bbox
            g_nx = max(8, int(math.ceil((gx1 - gx0) / global_dx_mm)))
            g_ny = max(8, int(math.ceil((gy1 - gy0) / global_dx_mm)))
            g_dx, g_dy = (gx1 - gx0) / g_nx, (gy1 - gy0) / g_ny
            g_xc = gx0 + (np.arange(g_nx) + 0.5) * g_dx
            g_yc = gy0 + (np.arange(g_ny) + 0.5) * g_dy
            g_fill = compute_board_thermal_copper_fill(board, cu_names, g_xc, g_yc, g_dx, g_dy)
            g_a_board, g_edge = compute_board_outline_and_edge(board, g_xc, g_yc, g_dx, g_dy)
            cu_slabs = [sl for sl in slabs if sl.kind == "copper"]
            z_cur = z_top_offset_mm
            cu_zs = []
            for sl in slabs:
                if sl.kind == "copper":
                    cu_zs.append(z_cur + 0.5 * sl.thickness_mm)
                z_cur += sl.thickness_mm
            diel_slabs = [sl for sl in slabs if sl.kind == "dielectric"]
            kd_xy = float(np.mean([sl.k_xy_w_mk for sl in diel_slabs])) if diel_slabs else 0.8
            kd_z = float(np.mean([sl.k_z_w_mk for sl in diel_slabs])) if diel_slabs else 0.3
            kc_m = float(np.mean([sl.k_xy_w_mk for sl in cu_slabs]))
            g_layers = [
                ThermalLayerSpec(
                    name=sl.name,
                    copper_thickness_m=sl.thickness_mm * 1.0e-3,
                    copper_fill=g_fill[ic],
                    z_mm=cu_zs[ic],
                    k_cu_w_per_mk=sl.k_xy_w_mk,
                    k_diel_xy_w_per_mk=kd_xy,
                    k_diel_z_w_per_mk=kd_z,
                )
                for ic, sl in enumerate(cu_slabs)
            ]
            g_sources = [
                HeatSourceSpec(
                    name=f"{refdes or 'ROI'}.{s.pin}",
                    layer=s.layer,
                    region=s.geometry.bounds,
                    contact_wkb_hex=s.geometry.wkb_hex,
                    power_w=s.power_w,
                )
                for s in pad_sources
                if s.power_w > 0.0
            ]
            g_mats = ThermalMaterialProps(
                k_cu_w_per_mk=kc_m,
                k_fr4_xy_w_per_mk=kd_xy,
                k_fr4_z_w_per_mk=kd_z,
                h_conv_top_w_per_m2k=top_h_w_m2k,
                h_conv_bottom_w_per_m2k=1.0e5 if bottom_isothermal else bottom_h_w_m2k,
                emissivity=emissivity,
                include_radiation=include_radiation,
                coating_top_m2k_per_w=r_coat_top,
                coating_bottom_m2k_per_w=r_coat_bot,
            )
            g_vias = extract_board_thermal_vias(board) if include_vias else []
            g_board_t_mm = sum(sl.thickness_mm for sl in slabs)
            g_model_args = {
                "layers": g_layers,
                "xc": g_xc,
                "yc": g_yc,
                "dx": g_dx,
                "dy": g_dy,
                "sources": g_sources,
                "vias": g_vias,
                "mats": g_mats,
                "board_t_mm": g_board_t_mm,
                "a_board": g_a_board,
                "edge": g_edge,
            }
            if not use_transient_25d:
                global_result = solve_thermal_25d(
                    g_layers,
                    g_xc,
                    g_yc,
                    g_dx,
                    g_dy,
                    heat_sources=g_sources,
                    thermal_vias=g_vias,
                    ambient_temp_c=ambient_c,
                    materials=g_mats,
                    default_board_thickness_mm=g_board_t_mm,
                    board_area_fraction=g_a_board,
                    edge_perimeter_m=g_edge,
                )

        if use_transient_25d:
            d_ext_m = mm_to_m(0.5 * float(g_model_args["dx"]))  # type: ignore[index]
        else:
            assert global_result is not None
            d_ext_m = mm_to_m(0.5 * float(global_result.dx_mm))
        faces = [
            (
                (slice(None), slice(None), 0),
                yc,
                np.full(ny, x0),
                kxy[:, :, 0],
                half[2][:, :, 0],
                dy * dz[:, :, 0],
            ),
            (
                (slice(None), slice(None), -1),
                yc,
                np.full(ny, x1),
                kxy[:, :, -1],
                half[2][:, :, -1],
                dy * dz[:, :, -1],
            ),
            (
                (slice(None), 0, slice(None)),
                np.full(nx, y0),
                xc,
                kxy[:, 0, :],
                half[1][:, 0, :],
                dx * dz[:, 0, :],
            ),
            (
                (slice(None), -1, slice(None)),
                np.full(nx, y1),
                xc,
                kxy[:, -1, :],
                half[1][:, -1, :],
                dx * dz[:, -1, :],
            ),
        ]
        if use_transient_25d:
            for slc, y_pts, x_pts, k_f, hr, a_f in faces:
                if lateral_bc == "dirichlet_25d":
                    g_lat = 1.0 / hr
                else:
                    r_ext = d_ext_m / np.maximum(k_f * a_f, 1.0e-18)
                    g_lat = 1.0 / (hr + r_ext)
                lat_diag[slc] += g_lat
                lat_face_meta.append((slc, g_lat, y_pts, x_pts))
        else:
            assert global_result is not None
            eval_25d, xg_min, xg_max, yg_min, yg_max = _build_25d_interpolator(global_result)
            for slc, y_pts, x_pts, k_f, hr, a_f in faces:
                if lateral_bc == "dirichlet_25d":
                    g_lat = 1.0 / hr
                else:
                    r_ext = d_ext_m / np.maximum(k_f * a_f, 1.0e-18)
                    g_lat = 1.0 / (hr + r_ext)
                xp = np.clip(x_pts, xg_min, xg_max)
                yp = np.clip(y_pts, yg_min, yg_max)
                z_q = np.repeat(z_c_mm, len(xp))
                y_q = np.tile(yp, nz)
                x_q = np.tile(xp, nz)
                t_ref = np.maximum(eval_25d(z_q, y_q, x_q).reshape(nz, len(xp)), 0.0)
                lat_diag[slc] += g_lat
                lat_terms.append((slc, g_lat, t_ref))

    diag_vec = g_mat.diagonal().copy()
    dg = diag_vec[:n_grid].reshape(shape)
    dg += lat_diag
    dg[0] += gt
    dg[-1] += gb
    g_mat.setdiag(diag_vec)
    g_csc = g_mat.tocsc()
    c_diag = coo_matrix(
        (c_vec, (np.arange(n_total), np.arange(n_total))), shape=(n_total, n_total)
    ).tocsc()

    p_unit_grid = q_inj_grid.copy()
    p_unit_grid[0] = q_inj_grid[0] / (1.0 + top_g * rt)
    q_top_direct = q_inj_grid[0] * (top_g * rt / (1.0 + top_g * rt))
    p_unit_full = np.zeros(n_total, dtype=np.float64)
    p_unit_full[:n_grid] = p_unit_grid.ravel()

    def _run_roi_trans(use_dt: float) -> dict[str, Any]:
        t_arr, intervals = _build_transient_time_steps(
            duration_s=duration_s,
            dt_s=use_dt,
            waveform=waveform,
            heat_s=heat_s,
            period_s=period_s,
            duty_cycle=duty_cycle,
        )
        lu_cache: dict[tuple[float, float], Any] = {}

        # Precompute time-dependent lateral face reference temperatures if transient_25d.
        face_series: list[list[np.ndarray]] | None = None
        if effective_lateral_coupling == "transient_25d" and g_model_args is not None:
            trans_25d = solve_transient_thermal_25d(
                g_model_args["layers"],
                g_model_args["xc"],
                g_model_args["yc"],
                g_model_args["dx"],
                g_model_args["dy"],
                time_points_s=t_arr,
                power_scale=lambda t: _transient_power_scale(
                    t,
                    waveform=waveform,
                    heat_s=heat_s,
                    period_s=period_s,
                    duty_cycle=duty_cycle,
                ),
                heat_sources=g_model_args["sources"],
                thermal_vias=g_model_args["vias"],
                ambient_temp_c=ambient_c,
                materials=g_model_args["mats"],
                default_board_thickness_mm=g_model_args["board_t_mm"],
                time_scheme=time_scheme,
                board_area_fraction=g_model_args["a_board"],
                edge_perimeter_m=g_model_args["edge"],
                record_snapshots=True,
            )
            face_series = [[] for _ in lat_face_meta]
            for fi, (_slc, _g_lat, _y_pts, x_pts) in enumerate(lat_face_meta):
                face_series[fi].append(np.zeros((nz, len(x_pts)), dtype=np.float64))
            for snap in trans_25d.snapshots:
                eval_snap, xg_min, xg_max, yg_min, yg_max = _build_25d_interpolator(snap)
                for fi, (_slc, _g_lat, y_pts, x_pts) in enumerate(lat_face_meta):
                    xp = np.clip(x_pts, xg_min, xg_max)
                    yp = np.clip(y_pts, yg_min, yg_max)
                    z_q = np.repeat(z_c_mm, len(xp))
                    y_q = np.tile(yp, nz)
                    x_q = np.tile(xp, nz)
                    face_series[fi].append(
                        np.maximum(eval_snap(z_q, y_q, x_q).reshape(nz, len(xp)), 0.0)
                    )

        def _factor(step_dt: float, theta: float) -> Any:
            key = (round(step_dt, 14), theta)
            if key not in lu_cache:
                lu_cache[key] = splu((c_diag / step_dt) + theta * g_csc)
            return lu_cache[key]

        def _lat_rhs_for_refs(
            refs: list[tuple[tuple[Any, ...], np.ndarray, np.ndarray]],
        ) -> np.ndarray:
            rhs_lat = np.zeros(shape, dtype=np.float64)
            for slc, g_lat, t_ref in refs:
                rhs_lat[slc] += g_lat * t_ref
            out_vec = np.zeros(n_total, dtype=np.float64)
            out_vec[:n_grid] = rhs_lat.ravel()
            return out_vec

        def _boundary_out(
            t_grid: np.ndarray,
            sc: float,
            refs: list[tuple[tuple[Any, ...], np.ndarray, np.ndarray]],
        ) -> float:
            q_out = (
                float(np.sum(gt * t_grid[0]))
                + float(np.sum(gb * t_grid[-1]))
                + sc * float(np.sum(q_top_direct))
            )
            for slc, g_lat, t_ref in refs:
                q_out += float(np.sum(g_lat * (t_grid[slc] - t_ref)))
            return q_out

        t_vec = np.zeros(n_total, dtype=np.float64)
        e_in = 0.0
        e_out = 0.0
        peak_series = [float(ambient_c)]
        pad_series: dict[str, list[float]] = {
            pin: [float(ambient_c)] for pin, _, _, _ in pad_weight_records
        }
        prev_scale: float | None = None

        for idx, (ta, tb, sc) in enumerate(intervals):
            h_dt = tb - ta
            is_disc = prev_scale is None or abs(sc - prev_scale) > 1.0e-12
            prev_scale = sc
            if face_series is not None:
                refs_a = [
                    (slc, g_lat, face_series[fi][idx])
                    for fi, (slc, g_lat, _y, _x) in enumerate(lat_face_meta)
                ]
                refs_b = [
                    (slc, g_lat, face_series[fi][idx + 1])
                    for fi, (slc, g_lat, _y, _x) in enumerate(lat_face_meta)
                ]
            else:
                refs_a = [(slc, g_lat, sc * t_ref) for slc, g_lat, t_ref in lat_terms]
                refs_b = refs_a

            if time_scheme == "backward_euler":
                sub_steps = [(h_dt, 1.0, refs_a, refs_b)]
            elif is_disc:
                refs_mid = [
                    (slc, g_lat, 0.5 * (ra + rb))
                    for (slc, g_lat, ra), (_, _, rb) in zip(refs_a, refs_b, strict=True)
                ]
                sub_steps = [
                    (0.5 * h_dt, 1.0, refs_a, refs_mid),
                    (0.5 * h_dt, 1.0, refs_mid, refs_b),
                ]
            else:
                sub_steps = [(h_dt, 0.5, refs_a, refs_b)]

            for sdt, theta, r_start, r_end in sub_steps:
                t_old = t_vec
                lu = _factor(sdt, theta)
                if theta == 1.0:
                    p_vec = sc * p_unit_full + _lat_rhs_for_refs(r_end)
                    rhs = (c_vec / sdt) * t_old + p_vec
                    t_vec = lu.solve(rhs)
                    out_step = _boundary_out(t_vec[:n_grid].reshape(shape), sc, r_end)
                else:
                    r_avg = [
                        (slc, g_lat, (1.0 - theta) * ra + theta * rb)
                        for (slc, g_lat, ra), (_, _, rb) in zip(r_start, r_end, strict=True)
                    ]
                    p_vec = sc * p_unit_full + _lat_rhs_for_refs(r_avg)
                    rhs = (c_vec / sdt) * t_old - (1.0 - theta) * (g_csc @ t_old) + p_vec
                    t_vec = lu.solve(rhs)
                    out_old = _boundary_out(t_old[:n_grid].reshape(shape), sc, r_start)
                    out_new = _boundary_out(t_vec[:n_grid].reshape(shape), sc, r_end)
                    out_step = (1.0 - theta) * out_old + theta * out_new
                e_in += sc * total_power_w * sdt
                e_out += out_step * sdt

            t_grid = t_vec[:n_grid].reshape(shape)
            peak_series.append(float(ambient_c + np.max(t_grid)))
            for pin, k_inj, w_2d, _pw in pad_weight_records:
                if k_inj == 0:
                    surf = (t_grid[0] + sc * q_inj_grid[0] * rt) / (1.0 + top_g * rt)
                else:
                    surf = t_grid[k_inj]
                pad_series[pin].append(float(ambient_c + np.sum(surf * w_2d)))

        e_stored = float(np.dot(c_vec, t_vec))
        e_ref = max(abs(e_in), abs(e_out), 1.0e-12)
        e_err = abs(e_in - e_stored - e_out) / e_ref
        return {
            "times_s": t_arr.tolist(),
            "peak_temp_c_series": peak_series,
            "pad_temps_c_series": pad_series,
            "final_peak_c": peak_series[-1],
            "final_pad_temps_c": {p: vals[-1] for p, vals in pad_series.items()},
            "energy_input_j": float(e_in),
            "energy_stored_j": float(e_stored),
            "energy_rejected_j": float(e_out),
            "energy_rel": float(e_err),
            "n_steps": len(intervals),
        }

    main = _run_roi_trans(dt_s)
    ts_conv: dict[str, Any] | None = None
    if time_step_check:
        dts = [dt_s, 0.5 * dt_s, 0.25 * dt_s]
        vals = [main["final_peak_c"]]
        for sub_dt in dts[1:]:
            vals.append(_run_roi_trans(sub_dt)["final_peak_c"])
        ts_conv = evaluate_refinement_series(
            dts, vals, expected_order=2.0 if time_scheme == "crank_nicolson" else 1.0
        ).to_dict()

    audit = ConservationAudit(
        checked=True,
        passed=main["energy_rel"] < 1.0e-3,
        energy_rel_error=main["energy_rel"],
        tolerance=1.0e-3,
        notes=(f"lateral_bc={lateral_bc}", f"vias_modeled={vias_modeled}", f"scheme={time_scheme}"),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "3D_Anisotropic_Transient_FVM_Multilayer_Via_Robin25D"
            if lateral_bc != "adiabatic"
            else "3D_Anisotropic_Transient_FVM_Multilayer_Via"
        ),
        material_basis=material_basis,
        validity_bounds=(
            f"cells={n_grid}, total_nodes={n_total}, vias_modeled={vias_modeled}",
            f"time_scheme={time_scheme}, waveform={waveform}, lateral_bc={lateral_bc}",
            f"lateral_coupling={effective_lateral_coupling}",
            "Radiation linearized at ambient_c",
        ),
        failure_conditions=(
            "Strongly nonlinear radiation at T >> ambient_c",
            (
                "Steady-scaled 2.5D lateral profile neglects global-board thermal lag"
                if effective_lateral_coupling == "steady_scaled_25d"
                else "One-way global-to-local 2.5D transient coupling neglects ROI feedback"
            ),
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()

    return {
        **main,
        "refdes": refdes,
        "bounds_mm": list(bounds_mm),
        "cells": int(n_grid),
        "total_nodes": int(n_total),
        "vias_in_roi": vias_modeled,
        "lateral_bc": lateral_bc,
        "lateral_coupling": lateral_coupling,
        "lateral_coupling_actual": effective_lateral_coupling,
        "time_scheme": time_scheme,
        "waveform": waveform,
        "dt_s": float(dt_s),
        "duration_s": float(duration_s),
        "time_step_check": ts_conv,
        "provenance": provenance,
    }
