"""Quasi-TEM sections. mm coordinates, SI per-metre matrices, +1 V first conductor."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu, spsolve
from shapely import STRtree, prepare
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net
from eprjphys.core.units import EPS0 as EPS0

C = 299792458.0


class NoReferenceGround(ValueError):  # noqa: N818
    """No single-ended potential reference exists in the modeled section."""


@dataclass(frozen=True)
class CrossSection2D:
    width_mm: float
    h_mm: float
    t_mm: float = 0.035
    er: float = 4.2
    gap_mm: float | None = None
    partner_width_mm: float | None = None
    upper_h_mm: float | None = None
    coplanar_mm: tuple[tuple[float, float], ...] = ()
    slots_mm: tuple[tuple[float, float], ...] = ()
    upper_slots_mm: tuple[tuple[float, float], ...] = ()
    undercut_mm: float = 0
    mask_mm: float = 0
    mask_er: float = 3.5
    mask_base_mm: float = 0
    # Bottom and top z coordinates of individual dielectric sheets
    sheets: tuple[tuple[float, float, float], ...] = ()
    partner_z_mm: float = 0
    ignored_overlapping_pour: bool = False
    partner_t_mm: float | None = None
    absent_lower_reference: bool = False
    absent_upper_reference: bool = False

    def thickness(self, index):
        return self.partner_t_mm if index == 1 and self.partner_t_mm is not None else self.t_mm

    def conductors(self):
        w = self.width_mm
        result = [(-w / 2, w / 2, 0.0)]
        if self.gap_mm is not None:
            left = w / 2 + self.gap_mm
            result.append((left, left + (self.partner_width_mm or w), self.partner_z_mm))
        return result


def _is_reference_polygon(board, poly) -> bool:
    return (
        is_ground_like_net(poly.net)
        or is_power_or_supply_net(poly.net)
        or (
            poly.net in board.nets
            and (board.nets[poly.net].is_ground or board.nets[poly.net].is_power)
        )
    )


class ReferenceCopperIndex:
    """Per-layer STRtree spatial index of pre-validated ground/power reference polygons."""

    def __init__(self, board, *, net: str | None = None) -> None:
        self._by_layer: dict[str, tuple[STRtree, list[Polygon]]] = {}
        self._nets: dict[str, list[str]] = {}
        self._openings: dict[str, STRtree] = {}
        by_layer_polys: dict[str, list[Polygon]] = {}
        for poly in board.polygons:
            if net is not None and poly.net != net:
                continue
            if not _is_reference_polygon(board, poly) or len(poly.exterior_mm) < 3:
                continue
            shp = Polygon(poly.exterior_mm, poly.holes_mm)
            if not shp.is_valid:
                shp = shp.buffer(0)
            if shp.is_empty:
                continue
            for piece in getattr(shp, "geoms", (shp,)):
                if piece.geom_type == "Polygon" and not piece.is_empty:
                    by_layer_polys.setdefault(poly.layer, []).append(piece)
                    self._nets.setdefault(poly.layer, []).append(poly.net)
        for layer, polys in by_layer_polys.items():
            if polys:
                prepare(polys)
                self._by_layer[layer] = (STRtree(polys), polys)

    def has_layer(self, layer: str) -> bool:
        return layer in self._by_layer

    def has_any(self) -> bool:
        return bool(self._by_layer)

    def query_intersecting(self, layer: str, geom) -> list[Polygon]:
        entry = self._by_layer.get(layer)
        if entry is None:
            return []
        tree, polys = entry
        idxs = tree.query(geom, predicate="intersects")
        return [polys[int(i)] for i in idxs]

    def covering_by_net(self, layer: str, geom) -> dict:
        """Only a continuous pour on one net can act as the local reference."""
        if layer not in self._by_layer:
            return {}
        tree, polys = self._by_layer[layer]
        groups = {}
        for i in tree.query(geom, predicate="intersects"):
            groups.setdefault(self._nets[layer][i], []).append(polys[i])
        result = {}
        for net, hits in groups.items():
            copper = hits[0] if len(hits) == 1 else unary_union(hits)
            if copper.covers(geom):
                result[net] = copper
        return result

    def circular_opening_mm(self, layer: str, x_mm: float, y_mm: float) -> float | None:
        """Diameter of a round, concentric void. Do not treat splits as antipads."""
        if layer not in self._by_layer:
            return None
        if layer not in self._openings:
            polygons = self._by_layer[layer][1]
            self._openings[layer] = STRtree(
                [Polygon(hole) for poly in polygons for hole in poly.interiors]
            )
        tree = self._openings[layer]
        for i in tree.query(Point(x_mm, y_mm), predicate="within"):
            coords = np.asarray(tree.geometries[i].exterior.coords)[:-1]
            if len(coords) < 8:
                continue
            radii = np.linalg.norm(coords - [x_mm, y_mm], axis=1)
            # Allow polygon rounding, but reject an off-centre or oblong cutout.
            if radii.min() >= 0.98 * radii.max():
                return float(2 * np.median(radii))
        return None


LayerReferenceCopperIndex = ReferenceCopperIndex


def extract_cross_section(
    board,
    seg,
    geom,
    gap_mm=None,
    partner_width_mm=None,
    *,
    copper_index: ReferenceCopperIndex | None = None,
    interval_digits: int = 6,
):
    """Intersect actual copper with the normal at the segment midpoint."""
    start, end = map(np.asarray, (seg.start_mm, seg.end_mm))
    mid = (start + end) * 0.5
    dx, dy = end - start
    normal = np.array([-dy, dx]) / max(math.hypot(dx, dy), 1.0e-12)
    extent = 3 * geom.h_mm + seg.width_mm + (gap_mm or 0) + (partner_width_mm or 0)
    line = LineString([mid - normal * extent, mid + normal * extent])

    def _intervals_from_hit(hit):
        raw = []
        for part in getattr(hit, "geoms", [hit]):
            if part.length > 1e-6:
                xs = [
                    round(float((np.array(p) - mid) @ normal), interval_digits) for p in part.coords
                ]
                lo_x, hi_x = min(xs), max(xs)
                if hi_x > lo_x:
                    raw.append((lo_x, hi_x))
        if not raw:
            return ()
        raw.sort()
        merged = [raw[0]]
        for lo_x, hi_x in raw[1:]:
            if lo_x < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi_x))
            else:
                merged.append((lo_x, hi_x))
        return tuple(merged)

    def _full_slot():
        if 2.0 * extent <= 1e-6:
            return ()
        lo_e = round(-float(extent), interval_digits)
        hi_e = round(float(extent), interval_digits)
        return ((lo_e, hi_e),) if hi_e > lo_e else ()

    board_has_ref = (
        copper_index.has_any()
        if copper_index is not None
        else any(_is_reference_polygon(board, p) for p in board.polygons)
    )

    def intervals(layer, slots=False):
        if copper_index is not None:
            if not copper_index.has_layer(layer):
                return _full_slot() if (slots and board_has_ref) else ()
            polys = copper_index.query_intersecting(layer, line)
            if not polys:
                return _full_slot() if slots else ()
            local_copper = polys[0] if len(polys) == 1 else unary_union(polys)
            hit = line.difference(local_copper) if slots else line.intersection(local_copper)
            return _intervals_from_hit(hit)

        polys = [
            Polygon(p.exterior_mm, p.holes_mm).buffer(0)
            for p in board.polygons_on_layer(layer)
            if _is_reference_polygon(board, p)
        ]
        if not polys:
            return _full_slot() if (slots and board_has_ref) else ()
        copper = polys[0] if len(polys) == 1 else unary_union(polys)
        hit = line.difference(copper) if slots else line.intersection(copper)
        return _intervals_from_hit(hit)

    def has_reference_layer(layer):
        if copper_index is not None:
            return copper_index.has_layer(layer)
        return any(_is_reference_polygon(board, p) for p in board.polygons_on_layer(layer))

    # Invariant: geom.reference_layers must be ordered to match (geom.h_mm, geom.h2_mm),
    # with refs[0] (i == 0) bound to h1 and refs[1] (i == 1) bound to h2. When explicit
    # dielectrics exist (thick > 0), h1/h2 and their dielectric sheets are rebuilt in
    # refs order; when absent (thick == 0), the pre-sorted (h1, h2) stay paired with refs.
    refs = geom.reference_layers
    h1 = geom.h_mm
    h2 = geom.h2_mm
    layers = board.ordered_stackup()
    sheets = []
    for i, ref in enumerate(refs):
        ids = [j for j, sheet in enumerate(layers) if sheet.name in (ref, seg.layer)]
        if len(ids) != 2:
            continue
        materials = [
            sheet for sheet in layers[min(ids) + 1 : max(ids)] if sheet.kind == "dielectric"
        ]
        if layers[ids[0]].name == ref:
            materials.reverse()
        thick = sum(sheet.thickness_m * 1000 for sheet in materials)
        if thick > 0:
            if i == 0:
                h1 = thick
            else:
                h2 = thick
        z = geom.t_mm if i else 0
        for sheet in materials:
            new = z + sheet.thickness_m * 1000 * (1 if i else -1)
            sheets.append((min(z, new), max(z, new), sheet.permittivity or geom.er))
            z = new
    # Some ECAD fixtures supply a zone outline without its clearance voids.
    # A single pixel cannot be both an excited conductor and ground. Exclude
    # only the conflicting copper interval and report the lost reference.
    pours = intervals(seg.layer)
    edges = [(-seg.width_mm / 2, seg.width_mm / 2)]
    if gap_mm is not None:
        left = seg.width_mm / 2 + gap_mm
        edges.append((left, left + (partner_width_mm or seg.width_mm)))
    clear = tuple(
        (a, b) for a, b in pours if all(b < lo - 1e-7 or a > hi + 1e-7 for lo, hi in edges)
    )
    return CrossSection2D(
        seg.width_mm,
        h1,
        geom.t_mm,
        geom.er,
        gap_mm,
        partner_width_mm,
        h2,
        clear,
        intervals(refs[0], True) if refs else (),
        intervals(refs[1], True) if len(refs) > 1 else (),
        min(0.75 * seg.width_mm, 2 * geom.t_mm / geom.etch_factor) if geom.etch_factor else 0,
        geom.soldermask_c2_mm if geom.include_soldermask and not h2 else 0,
        geom.soldermask_er,
        geom.soldermask_c1_mm if geom.include_soldermask and not h2 else 0,
        tuple(sheets),
        ignored_overlapping_pour=clear != pours,
        absent_lower_reference=not refs or not has_reference_layer(refs[0]),
        absent_upper_reference=len(refs) < 2 or not has_reference_layer(refs[1]),
    )


def _axis(points, h, resolution):
    # Geometric grading at every material interface and metal edge.
    knots = sorted(set(round(x, 9) for x in points))
    values = [knots[0]]
    for lo, hi in zip(knots, knots[1:], strict=False):
        ratio = 1 + 2 / resolution
        n = max(
            1, math.ceil(math.log1p((hi - lo) * resolution * 6 * (ratio - 1) / h) / math.log(ratio))
        )
        offsets = (
            np.expm1(np.arange(1, n + 1) * math.log(ratio))
            * (hi - lo)
            / 2
            / math.expm1(n * math.log(ratio))
        )
        values.extend(lo + offsets)
        values.extend(hi - offsets[:-1][::-1])
        values.append(hi)
    return np.array(values)


def _section_axis(points, h, resolution, *, open_lo, open_hi, scale_fn=None, open_scale=1.6):
    knots = sorted(set(round(v, 9) for v in points))
    values = [knots[0]]
    ratio = 1.0 + 2.0 / resolution
    lr = math.log(ratio)
    lr_open = math.log(1.0 + (2.0 * open_scale) / resolution)
    last_idx = len(knots) - 2
    min_cell = h / (12.0 * resolution)
    for idx, (lo, hi) in enumerate(zip(knots, knots[1:], strict=False)):
        span = hi - lo
        if idx == 0 and open_lo:
            hl = scale_fn(hi) if scale_fn is not None else h
            n = max(1, math.ceil(math.log1p(span * 24.0 / hl) / lr_open))
            offs = np.expm1(np.arange(1, n + 1) * lr_open) * span / np.expm1(n * lr_open)
            values.extend((hi - offs[:-1])[::-1])
            values.append(hi)
        elif idx == last_idx and open_hi:
            hl = scale_fn(lo) if scale_fn is not None else h
            n = max(1, math.ceil(math.log1p(span * 24.0 / hl) / lr_open))
            offs = np.expm1(np.arange(1, n + 1) * lr_open) * span / np.expm1(n * lr_open)
            values.extend(lo + offs[:-1])
            values.append(hi)
        else:
            hl_lo = scale_fn(lo) if scale_fn is not None else h
            hl_hi = scale_fn(hi) if scale_fn is not None else h
            if span <= min_cell:
                values.append(hi)
                continue
            if abs(hl_lo - hl_hi) <= 1e-9 * max(hl_lo, hl_hi):
                n = max(1, math.ceil(math.log1p(span * 12.0 / hl_lo) / lr))
                offs = np.expm1(np.arange(1, n + 1) * lr) * span / 2.0 / np.expm1(n * lr)
                values.extend(lo + offs)
                values.extend(hi - offs[:-1][::-1])
                values.append(hi)
            else:
                mid = lo + span * hl_hi / (hl_lo + hl_hi)
                sp1 = mid - lo
                if sp1 <= hl_lo / (12.0 * resolution):
                    values.append(mid)
                else:
                    n1 = max(1, math.ceil(math.log1p(sp1 * 24.0 / hl_lo) / lr))
                    offs1 = np.expm1(np.arange(1, n1 + 1) * lr) * sp1 / np.expm1(n1 * lr)
                    values.extend(lo + offs1)
                sp2 = hi - mid
                if sp2 <= hl_hi / (12.0 * resolution):
                    values.append(hi)
                else:
                    n2 = max(1, math.ceil(math.log1p(sp2 * 24.0 / hl_hi) / lr))
                    offs2 = np.expm1(np.arange(1, n2 + 1) * lr) * sp2 / np.expm1(n2 * lr)
                    values.extend((hi - offs2[:-1])[::-1])
                    values.append(hi)
    return np.array(values)


def _mesh(xs, res, backend="fem"):
    h, t = xs.h_mm, xs.t_mm
    traces = xs.conductors()
    edges = [v for a, b, _ in traces for v in (a, b)]
    edges.extend(v for ab in xs.coplanar_mm for v in ab)
    if xs.undercut_mm:
        for a, b, _ in traces:
            edges.extend([a + xs.undercut_mm / 2, b - xs.undercut_mm / 2])
    pad = 10 * max(h, min(xs.width_mm, 3 * h))
    # Slots remove ground; a slot must never expand the domain and add new ground.
    lo, hi = min(edges) - pad, max(edges) + pad
    edges.extend(v for ab in xs.slots_mm + xs.upper_slots_mm for v in ab if lo < v < hi)
    trace_tops = [y + xs.thickness(i) for i, (_, _, y) in enumerate(traces)]
    top = t + xs.upper_h_mm if xs.upper_h_mm else max(trace_tops) + pad
    z_knots = [
        -h,
        0,
        t,
        top,
        t + xs.mask_mm,
        xs.mask_base_mm,
        *[v for a, b, _ in xs.sheets for v in (a, b)],
        *[y for _, _, y in traces],
        *trace_tops,
    ]
    if backend != "fem":
        x = _axis([lo, *edges, hi], h, res)
        z = _axis(z_knots, h, res)
        return x, z

    c_lo = min(a for a, _, _ in traces)
    c_hi = max(b for _, b, _ in traces)
    near = 0.5 * h

    def dist_c(v):
        if c_lo - near <= v <= c_hi + near:
            return 0.0
        return min(abs(v - (c_lo - near)), abs(v - (c_hi + near)))

    has_pours = bool(xs.coplanar_mm or xs.slots_mm or xs.upper_slots_mm)
    open_scale = 1.6 if has_pours else 1.0

    x = _section_axis(
        [lo, *edges, hi],
        h,
        res,
        open_lo=True,
        open_hi=True,
        scale_fn=lambda v: h + 8.0 * dist_c(v),
        open_scale=open_scale,
    )
    z = _section_axis(
        z_knots,
        h,
        res,
        open_lo=False,
        open_hi=xs.upper_h_mm is None,
        scale_fn=None,
        open_scale=open_scale,
    )
    return x, z


def _labels(xs, x, z):
    labels = np.full(x.shape, -1, dtype=int)
    tol = 1e-9

    def between(x, a, b):
        return (x >= a - tol) & (x <= b + tol)

    for level, slots in (
        (None if xs.absent_lower_reference else -xs.h_mm, xs.slots_mm),
        (
            xs.t_mm + xs.upper_h_mm if xs.upper_h_mm and not xs.absent_upper_reference else None,
            xs.upper_slots_mm,
        ),
    ):
        if level is not None:
            ground = abs(z - level) < tol
            for a, b in slots:
                ground &= ~between(x, a, b)
            labels[ground] = 0
    for a, b in xs.coplanar_mm:
        labels[between(x, a, b) & between(z, 0, xs.t_mm)] = 0
    for i, (a, b, y) in enumerate(xs.conductors(), 1):
        thickness = xs.thickness(i - 1)
        cut = (z - y) * xs.undercut_mm / (2 * max(thickness, tol))
        metal = between(x, a + cut, b - cut) & between(z, y, y + thickness)
        if np.any(labels[metal] >= 0):
            raise ValueError("Overlapping conductors in section")
        labels[metal] = i
    return labels


def _dielectric(xs, x, z):
    er = np.where((z < 0) | bool(xs.upper_h_mm), xs.er, 1.0)
    for a, b, value in xs.sheets:
        er = np.where((z > a) & (z < b), value, er)
    if xs.mask_mm:
        coat = z < xs.mask_base_mm
        for a, b, _ in xs.conductors():
            coat |= (x > a - xs.mask_mm) & (x < b + xs.mask_mm) & (z < xs.t_mm + xs.mask_mm)
        er = np.where((z >= 0) & coat, xs.mask_er, er)
    return er


def _volume(x, z, eps):
    idx = np.arange(x.size * z.size).reshape(z.size, x.size)
    dx, dz = np.diff(x)[None, :], np.diff(z)[:, None]
    # Split each rectangular cell between its four edges.
    u, v = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel()
    w, r = idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    gx, gz = (eps * dz / dx / 2).ravel(), (eps * dx / dz / 2).ravel()
    i, j, g = np.r_[u, w, u, v], np.r_[v, r, w, r], np.r_[gx, gx, gz, gz]
    return sparse.coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[i, j, i, j], np.r_[i, j, j, i])), shape=(idx.size, idx.size)
    ).tocsr()


# Exact rational P2 Lagrange stiffness tables on a unit cell split into two right triangles
# along (0, 0) -> (1, 1); 9 nodes ordered as ix_local * 3 + iz_local for ix, iz in {0, 1, 2}.
_P2_S1D = np.array([[3.0, -4.0, 1.0], [-4.0, 8.0, -4.0], [1.0, -4.0, 3.0]]) / 6.0
_P2_M1D = np.array([[8.0, -8.0], [-8.0, 8.0]]) / 6.0
_P2_AX_LO = np.zeros((9, 9))
_P2_AZ_LO = np.zeros((9, 9))
_P2_AX_HI = np.zeros((9, 9))
_P2_AZ_HI = np.zeros((9, 9))
_P2_AX_LO[np.ix_([0, 3, 6], [0, 3, 6])] = _P2_S1D
_P2_AX_LO[np.ix_([4, 7], [4, 7])] = _P2_M1D
_P2_AZ_LO[np.ix_([6, 7, 8], [6, 7, 8])] = _P2_S1D
_P2_AZ_LO[np.ix_([3, 4], [3, 4])] = _P2_M1D
_P2_AX_HI[np.ix_([2, 5, 8], [2, 5, 8])] = _P2_S1D
_P2_AX_HI[np.ix_([1, 4], [1, 4])] = _P2_M1D
_P2_AZ_HI[np.ix_([0, 1, 2], [0, 1, 2])] = _P2_S1D
_P2_AZ_HI[np.ix_([4, 5], [4, 5])] = _P2_M1D

_P2_B8 = np.array([0, 1, 2, 3, 5, 6, 7, 8])
_P2_KD = 1.7 * (1.3 * _P2_AX_LO + 0.7 * _P2_AZ_LO) + 2.3 * (1.3 * _P2_AX_HI + 0.7 * _P2_AZ_HI)
_P2_K8D = _P2_KD[np.ix_(_P2_B8, _P2_B8)] - (
    np.outer(_P2_KD[_P2_B8, 4], _P2_KD[4, _P2_B8]) / _P2_KD[4, 4]
)
_P2_R8, _P2_C8 = np.where(np.abs(_P2_K8D) > 1e-14)
_P2_AX_LO_8 = _P2_AX_LO[_P2_B8[_P2_R8], _P2_B8[_P2_C8]]
_P2_AZ_LO_8 = _P2_AZ_LO[_P2_B8[_P2_R8], _P2_B8[_P2_C8]]
_P2_AX_HI_8 = _P2_AX_HI[_P2_B8[_P2_R8], _P2_B8[_P2_C8]]
_P2_AZ_HI_8 = _P2_AZ_HI[_P2_B8[_P2_R8], _P2_B8[_P2_C8]]
_P2_AX_LO_B4, _P2_AZ_LO_B4 = _P2_AX_LO[_P2_B8, 4], _P2_AZ_LO[_P2_B8, 4]
_P2_AX_HI_B4, _P2_AZ_HI_B4 = _P2_AX_HI[_P2_B8, 4], _P2_AZ_HI[_P2_B8, 4]
_P2_R9, _P2_C9 = np.where(np.abs(_P2_KD) > 1e-14)
_P2_AX_LO_9, _P2_AZ_LO_9 = _P2_AX_LO[_P2_R9, _P2_C9], _P2_AZ_LO[_P2_R9, _P2_C9]
_P2_AX_HI_9, _P2_AZ_HI_9 = _P2_AX_HI[_P2_R9, _P2_C9], _P2_AZ_HI[_P2_R9, _P2_C9]


_AUTO_BACKEND = "fem" if find_spec("skfem") else "fvm"


def _pcg_dielectric(k_diel_ff, rhs_diel, lu_air, u_air, tol):
    u_diel = u_air.copy()
    r = rhs_diel - k_diel_ff @ u_diel
    r_norm0 = np.maximum(np.linalg.norm(rhs_diel, axis=0), 1e-30)
    converged = bool(np.all(np.linalg.norm(r, axis=0) <= tol * r_norm0))
    if not converged:
        z_p = lu_air.solve(r).reshape(*rhs_diel.shape)
        p = z_p.copy()
        rz = np.sum(r * z_p, axis=0)
        for _ in range(25):
            ap = k_diel_ff @ p
            p_ap = np.sum(p * ap, axis=0)
            alpha = np.where(p_ap > 1e-30, rz / np.maximum(p_ap, 1e-30), 0.0)
            u_diel += p * alpha[None, :]
            r -= ap * alpha[None, :]
            if np.all(np.linalg.norm(r, axis=0) <= tol * r_norm0):
                converged = True
                break
            z_p = lu_air.solve(r).reshape(*rhs_diel.shape)
            rz_new = np.sum(r * z_p, axis=0)
            beta = np.where(rz > 1e-30, rz_new / np.maximum(rz, 1e-30), 0.0)
            p = z_p + p * beta[None, :]
            rz = rz_new
    if not converged or np.any(np.linalg.norm(rhs_diel - k_diel_ff @ u_diel, axis=0) > tol * r_norm0):
        u_diel = spsolve(k_diel_ff.tocsc(), rhs_diel).reshape(*rhs_diel.shape)
    return u_diel


def _solve_p2_structured(xs, x, z, need_fields: bool):
    """Vectorized P2 triangle FEM with exact Schur condensation of interior cell DOFs."""
    nx2, nz2 = 2 * x.size - 1, 2 * z.size - 1
    xh = np.empty(nx2)
    xh[0::2] = x
    xh[1::2] = 0.5 * (x[:-1] + x[1:])
    zh = np.empty(nz2)
    zh[0::2] = z
    zh[1::2] = 0.5 * (z[:-1] + z[1:])
    xx, zz = np.meshgrid(xh, zh, indexing="ij")
    labels = _labels(xs, xx.ravel(), zz.ravel())
    if not np.any(labels == 0):
        raise NoReferenceGround("Cross-section has no reference ground nodes")

    dx = np.diff(x)[:, None]
    dz = np.diff(z)[None, :]
    x0, z0_g = np.broadcast_arrays(x[:-1, None], z[None, :-1])
    x1, z1_g = np.broadcast_arrays(x[1:, None], z[None, 1:])
    xm, zm = 0.5 * (x0 + x1), 0.5 * (z0_g + z1_g)
    elo = (
        _dielectric(xs, xm, z0_g + 1e-12)
        + _dielectric(xs, x1 - 1e-12, zm)
        + _dielectric(xs, xm, zm)
    ).ravel() / 3.0
    ehi = (
        _dielectric(xs, xm, zm)
        + _dielectric(xs, xm, z1_g - 1e-12)
        + _dielectric(xs, x0 + 1e-12, zm)
    ).ravel() / 3.0

    ii, jj = np.meshgrid(2 * np.arange(x.size - 1), 2 * np.arange(z.size - 1), indexing="ij")
    base = (ii * nz2 + jj).ravel()
    centers = ((ii + 1) * nz2 + (jj + 1)).ravel()
    cond = labels[centers] < 0

    active = np.ones(nx2 * nz2, dtype=bool)
    active[centers[cond]] = False
    free = (labels < 0) & active
    free_map = np.full(nx2 * nz2, -1, dtype=np.int32)
    n_free = int(free.sum())
    free_map[free] = np.arange(n_free, dtype=np.int32)

    wx = (dz / dx).ravel()
    wz = (dx / dz).ravel()
    off8 = (_P2_B8 // 3) * nz2 + (_P2_B8 % 3)

    r_parts, c_parts, va_parts, vd_parts = [], [], [], []
    if np.any(cond):
        wxc, wzc = wx[cond][:, None], wz[cond][:, None]
        elc, ehc = elo[cond][:, None], ehi[cond][:, None]
        k44a = (16.0 / 6.0) * (wxc + wzc)
        kb4a = (
            wxc * (_P2_AX_LO_B4 + _P2_AX_HI_B4)[None, :]
            + wzc * (_P2_AZ_LO_B4 + _P2_AZ_HI_B4)[None, :]
        )
        v8a = (
            wxc * (_P2_AX_LO_8 + _P2_AX_HI_8)[None, :]
            + wzc * (_P2_AZ_LO_8 + _P2_AZ_HI_8)[None, :]
            - (kb4a[:, _P2_R8] * kb4a[:, _P2_C8]) / k44a
        )
        k44d = (8.0 / 6.0) * (elc + ehc) * (wxc + wzc)
        kb4d = elc * (wxc * _P2_AX_LO_B4[None, :] + wzc * _P2_AZ_LO_B4[None, :]) + ehc * (
            wxc * _P2_AX_HI_B4[None, :] + wzc * _P2_AZ_HI_B4[None, :]
        )
        v8d = (
            elc * (wxc * _P2_AX_LO_8[None, :] + wzc * _P2_AZ_LO_8[None, :])
            + ehc * (wxc * _P2_AX_HI_8[None, :] + wzc * _P2_AZ_HI_8[None, :])
            - (kb4d[:, _P2_R8] * kb4d[:, _P2_C8]) / k44d
        )
        r_parts.append((base[cond][:, None] + off8[_P2_R8][None, :]).ravel())
        c_parts.append((base[cond][:, None] + off8[_P2_C8][None, :]).ravel())
        va_parts.append(v8a.ravel())
        vd_parts.append(v8d.ravel())

    if not np.all(cond):
        off9 = (np.arange(9) // 3) * nz2 + (np.arange(9) % 3)
        wxu, wzu = wx[~cond][:, None], wz[~cond][:, None]
        elu, ehu = elo[~cond][:, None], ehi[~cond][:, None]
        v9a = (
            wxu * (_P2_AX_LO_9 + _P2_AX_HI_9)[None, :] + wzu * (_P2_AZ_LO_9 + _P2_AZ_HI_9)[None, :]
        )
        v9d = elu * (wxu * _P2_AX_LO_9[None, :] + wzu * _P2_AZ_LO_9[None, :]) + ehu * (
            wxu * _P2_AX_HI_9[None, :] + wzu * _P2_AZ_HI_9[None, :]
        )
        r_parts.append((base[~cond][:, None] + off9[_P2_R9][None, :]).ravel())
        c_parts.append((base[~cond][:, None] + off9[_P2_C9][None, :]).ravel())
        va_parts.append(v9a.ravel())
        vd_parts.append(v9d.ravel())

    rows_all = np.concatenate(r_parts) if len(r_parts) > 1 else r_parts[0]
    cols_all = np.concatenate(c_parts) if len(c_parts) > 1 else c_parts[0]
    vals_air = np.concatenate(va_parts) if len(va_parts) > 1 else va_parts[0]
    vals_diel = np.concatenate(vd_parts) if len(vd_parts) > 1 else vd_parts[0]

    rf_idx = free_map[rows_all]
    cf_idx = free_map[cols_all]
    ff_mask = (rf_idx >= 0) & (cf_idx >= 0)
    fx_mask = (rf_idx >= 0) & (cf_idx < 0) & (labels[cols_all] > 0)
    dd_mask = (rf_idx < 0) & (cf_idx < 0) & (labels[rows_all] > 0) & (labels[cols_all] > 0)

    n_cond = len(xs.conductors())
    phi_all = (labels[:, None] == np.arange(1, n_cond + 1)).astype(float)
    phi_all[~active] = 0.0

    ff_r, ff_c = rf_idx[ff_mask], cf_idx[ff_mask]
    fx_r, fx_c_orig = rf_idx[fx_mask], cols_all[fx_mask]
    dd_r_orig, dd_c_orig = rows_all[dd_mask], cols_all[dd_mask]

    e_dd_air = (phi_all[dd_r_orig] * vals_air[dd_mask][:, None]).T @ phi_all[dd_c_orig]
    e_dd_diel = (phi_all[dd_r_orig] * vals_diel[dd_mask][:, None]).T @ phi_all[dd_c_orig]
    if n_free == 0:
        u_air = np.zeros((0, n_cond), dtype=float)
        u_diel = np.zeros((0, n_cond), dtype=float)
        cap_air = EPS0 * e_dd_air
        cap_diel = EPS0 * e_dd_diel
    else:
        k_air_ff = sparse.coo_matrix(
            (vals_air[ff_mask], (ff_r, ff_c)), shape=(n_free, n_free)
        ).tocsc()
        rhs_air = np.zeros((n_free, n_cond), dtype=float)
        np.add.at(rhs_air, fx_r, -vals_air[fx_mask][:, None] * phi_all[fx_c_orig])
        lu_air = splu(
            k_air_ff,
            permc_spec="MMD_AT_PLUS_A",
            diag_pivot_thresh=0.0,
            options=dict(SymmetricMode=True),
        )
        u_air = lu_air.solve(rhs_air).reshape(n_free, n_cond)
        cap_air = EPS0 * (e_dd_air - u_air.T @ rhs_air)

        k_diel_ff = sparse.coo_matrix(
            (vals_diel[ff_mask], (ff_r, ff_c)), shape=(n_free, n_free)
        ).tocsr()
        rhs_diel = np.zeros((n_free, n_cond), dtype=float)
        np.add.at(rhs_diel, fx_r, -vals_diel[fx_mask][:, None] * phi_all[fx_c_orig])

        u_diel = _pcg_dielectric(k_diel_ff, rhs_diel, lu_air, u_air, 1e-8 if need_fields else 1e-5)
        cap_diel = EPS0 * (
            e_dd_diel - 2.0 * (u_diel.T @ rhs_diel) + u_diel.T @ (k_diel_ff @ u_diel)
        )

    matrices = [0.5 * (cap_air + cap_air.T), 0.5 * (cap_diel + cap_diel.T)]
    if not need_fields:
        return matrices, (None, None)
    corner_idx = (2 * np.arange(x.size))[None, :] * nz2 + (2 * np.arange(z.size))[:, None]
    fields = []
    for u_f in (u_air, u_diel):
        phi0 = phi_all[:, 0].copy()
        phi0[free] = u_f[:, 0]
        fields.append(phi0[corner_idx])
    return matrices, fields


def _solve(xs, x, z, backend, need_fields=False):
    if backend == "fem":
        return _solve_p2_structured(xs, x, z, need_fields)
    xx, zz = np.meshgrid(x, z)
    labels = _labels(xs, xx.ravel(), zz.ravel())
    if not np.any(labels == 0):
        raise NoReferenceGround("Cross-section has no reference ground nodes")
    indices = np.arange(labels.size).reshape(xx.shape)
    eps = _dielectric(xs, *np.meshgrid((x[1:] + x[:-1]) / 2, (z[1:] + z[:-1]) / 2))

    def stiffness(air):
        return _volume(x, z, 1 if air else eps)

    n = len(xs.conductors())
    free = labels < 0
    matrices = []
    fields = []
    for air in (True, False):
        k = stiffness(air)
        phi = (labels[:, None] == np.arange(1, n + 1)).astype(float)
        rhs = -(k @ phi)[free]
        block = k[free][:, free]
        if air:
            lu = splu(block.tocsc(), permc_spec="MMD_AT_PLUS_A",
                      diag_pivot_thresh=0.0, options={"SymmetricMode": True})
            vacuum = lu.solve(rhs).reshape(-1, n)
            phi[free] = vacuum
        else:
            phi[free] = _pcg_dielectric(block.tocsr(), rhs, lu, vacuum, 1e-10)
        cap = EPS0 * (phi.T @ (k @ phi))
        matrices.append((cap + cap.T) / 2)
        fields.append(phi[indices, 0])
    return matrices, fields


def _compute(xs, backend, res, fields):
    x, z = _mesh(xs, res, backend=backend)
    (air, cap), (vacuum, phi) = _solve(xs, x, z, backend, need_fields=bool(fields))
    inductance = np.linalg.inv(air) / C**2

    def mode(v):
        q = np.array(v) / np.linalg.norm(v)
        return math.sqrt((q @ inductance @ q) / (q @ cap @ q))

    result = {
        **tags("field_2d_" + backend),
        "backend": backend,
        "warnings": ["overlapping_coplanar_pour_omitted"] if xs.ignored_overlapping_pour else [],
        "c0_f_m": air.tolist(),
        "c_f_m": cap.tolist(),
        "l_h_m": inductance.tolist(),
        "z0_ohm": math.sqrt(inductance[0, 0] / cap[0, 0]),
        "eps_eff": float(cap[0, 0] / air[0, 0]),
    }
    if len(cap) == 2:
        result.update(
            z_odd_ohm=mode([1, -1]), z_even_ohm=mode([1, 1]), z_diff_ohm=2 * mode([1, -1])
        )
    if fields:

        def magnitude(v):
            return np.hypot(*np.gradient(v, z * 0.001, x * 0.001))

        e = magnitude(phi)
        h = magnitude(vacuum) * EPS0 * C * math.sqrt(result["eps_eff"])
        metal = _labels(xs, *np.meshgrid(x, z)) >= 0
        result["fields"] = dict(
            x_mm=x.tolist(),
            z_mm=z.tolist(),
            phi_v=phi.tolist(),
            e_v_m=e.tolist(),
            h_a_m=h.tolist(),
            sheet_j_a_m=np.where(metal, 2 * h, 0).tolist(),
            poynting_w_m2=(e * h * 0.5).tolist(),
        )
    return result


def solve_cross_section(
    xs: CrossSection2D,
    *,
    backend="auto",
    resolution=10,
    fields=False,
    cache_dir=None,
    cache_size=128,
):
    backend_norm = backend.strip().lower() if isinstance(backend, str) else backend
    if backend_norm in ("auto", "bem"):
        backend = _AUTO_BACKEND
    elif backend_norm == "fdm":
        backend = "fvm"
    else:
        backend = backend_norm
    if backend not in ("fvm", "fem") or not 3 <= resolution <= 60:
        raise ValueError("Invalid mesh resolution or field backend")
    if min(xs.width_mm, xs.h_mm, xs.er) <= 0 or min(xs.t_mm, xs.thickness(1)) < 0:
        raise ValueError("Invalid section dimensions")

    def quant(v):
        if isinstance(v, float):
            return round(v, 7)
        if isinstance(v, (tuple, list)):
            return [quant(i) for i in v]
        return v

    key = json.dumps(
        ["v4", backend, resolution, fields, *map(quant, asdict(xs).values())], allow_nan=False
    )
    home = Path(os.getenv("EPRJPHYS_HOME", Path.home() / ".eprjphys"))
    folder = Path(cache_dir or home / "xs_cache")
    path = folder / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    if cache_size:
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(path.read_bytes())
            path.touch()
            return data
    result = _compute(xs, backend, resolution, fields)
    if cache_size:
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                stream.write(json.dumps(result, allow_nan=False).encode())
            os.replace(stream.name, path)
            for old in sorted(
                folder.glob("[0-9a-f]" * 64 + ".json"), key=lambda p: p.stat().st_mtime_ns
            )[:-cache_size]:
                old.unlink()
    return result


def via_fringe_half_f(
    barrel_mm, pad_mm, aperture_mm, return_mm, er, length_mm, *, tip_er=1.0,
    foil_mm=0.035, resolution=5, return_bulk=False,
):
    """Excess C on one side of a plane, using radii in mm and a coaxial return.

    A zero length denotes the end face, with fringing into the exterior medium.
    For an interior plane the symmetry boundary is halfway to the next plane.
    Remove the energy of the same length of uniform coax on the same radial grid.
    When requested, also return the portion stored in the lossy substrate.
    """
    if not (
        0 < barrel_mm <= pad_mm < aperture_mm <= return_mm < math.inf
        and 0 <= length_mm < math.inf and 0 < foil_mm < math.inf
        and 1 <= er < math.inf and 1 <= tip_er < math.inf and resolution >= 1
    ):
        raise ValueError("Invalid axial fringe cell")
    gap = aperture_mm - pad_mm
    tip = length_mm == 0
    height = foil_mm / 2 + 6 * gap if tip else length_mm
    face = min(foil_mm / 2, height)
    r = _axis([0, barrel_mm, pad_mm, aperture_mm, return_mm], gap, resolution)
    z = _axis([0, face, height], gap, resolution)
    x, y = (a.ravel() for a in np.meshgrid(r, z))
    eps = np.where(z[1:, None] <= face + 1e-9, er, tip_er if tip else er)
    radial = (r[1:] + r[:-1]) / 2
    matrix = _volume(r, z, radial[None, :] * eps)
    foil = y <= face + 1e-9
    pos = (x <= pad_mm + 1e-9) & foil
    neg = (x >= aperture_mm - 1e-9) & foil
    base = 0.0
    if not tip:
        pos |= x <= barrel_mm + 1e-9
        neg |= x >= return_mm - 1e-9
        # Series combination of radial cells. This tends to er*h/log(b/a).
        inside = radial > barrel_mm
        base = er * height / np.sum(np.diff(r)[inside] / radial[inside])
    free = ~(pos | neg)
    phi = pos.astype(float)
    phi[free] = spsolve(matrix[free][:, free], -(matrix @ phi)[free])
    scale = 2 * np.pi * EPS0 * 1e-3
    cap = float(max(0.0, phi @ (matrix @ phi) - base) * scale)
    if not return_bulk:
        return cap
    if not tip or tip_er == er:
        return cap, cap
    # Use the solved potential on the dielectric cells alone. Re-solving
    # with the air cells removed would redistribute the electric field.
    bulk = _volume(r, z, radial[None, :] * er * (z[1:, None] <= face + 1e-9))
    return cap, float(np.clip(phi @ (bulk @ phi) * scale, 0.0, cap))


def axisymmetric_capacitance(
    inner_mm, outer_mm, er, *, backend="fvm", resolution=28, pad_thickness_mm=None
):
    """Axisymmetric Laplace benchmark (F/m) or coplanar annular pad (F).

    Integrate 2*pi*r*epsilon*|grad phi|² on the meridional half section.
    The pad model includes the mirror half and truncates the fringe at six gaps.
    """
    if not 0 < inner_mm < outer_mm or er < 1 or backend not in ("fvm", "fem"):
        raise ValueError("Check axisymmetric section and backend")
    if pad_thickness_mm is None:
        x = np.geomspace(inner_mm, outer_mm, resolution + 1)
        z = np.linspace(0, 1, 5)

        def fixed(r, y):
            return np.isclose(r, inner_mm), np.isclose(r, outer_mm)

        length_scale = 1.0
    else:
        gap = outer_mm - inner_mm
        top = pad_thickness_mm / 2
        x = _axis([0, inner_mm, outer_mm, outer_mm + 6 * gap], gap, resolution)
        z = _axis([0, top, top + 6 * gap], gap, resolution)

        def fixed(r, y):
            return (r <= inner_mm + 1e-9) & (y <= top + 1e-9), (r >= outer_mm - 1e-9) & (
                y <= top + 1e-9
            )

        length_scale = 0.002
    if backend == "fem":
        from skfem import Basis, BilinearForm, ElementTriP2, MeshTri, asm
        from skfem.helpers import dot, grad

        basis = Basis(MeshTri.init_tensor(x, z), ElementTriP2())

        @BilinearForm
        def energy(u, v, w):
            return w.x[0] * dot(grad(u), grad(v))

        matrix = asm(energy, basis)
        pos, neg = fixed(*basis.doflocs)
    else:
        matrix = _volume(x, z, (x[1:] + x[:-1])[None, :] / 2)
        pos, neg = fixed(*[a.ravel() for a in np.meshgrid(x, z)])
    free = ~(pos | neg)
    phi = pos.astype(float)
    phi[free] = spsolve(matrix[free][:, free], -(matrix @ phi)[free])
    return float(phi @ (matrix @ phi) * length_scale * 2 * np.pi * EPS0 * er)
