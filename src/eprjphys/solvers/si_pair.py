"""Coupled spans of two *independently* routed legs in physical port order.

Represent each interval as two passive networks in an orthonormal voltage/current
basis. Unpaired lengths and discontinuities remain physical, not extra skew tails.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, replace

import numpy as np
from shapely import STRtree, get_coordinates, prepare
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net

from .mesh_geometry import to_polygon_geom
from .progressive_hooks import check_solver_cancelled
from .si_line_rlgc import C0, MIX, LineSpec
from .si_via_ladder import via_elements

_TOL = 1e-7


@dataclass(frozen=True)
class Span:
    start: tuple
    end: tuple
    geometry: object
    line: LineSpec
    void: bool

    @property
    def direction(self):
        return np.subtract(self.end, self.start) / self.line.length_mm


@dataclass
class PairSection:
    chains: tuple
    basis: np.ndarray | None = None  # physical -> local wave coordinates


class ReferenceCuts:
    """Resolve reference changes along a segment, including holes and split pours."""

    def __init__(self, board):
        self.planes = {}
        self.boundaries = {}
        for layer in board.copper_layers():
            check_solver_cancelled()
            by_net = defaultdict(list)
            for p in board.polygons_on_layer(layer.name):
                net = board.nets.get(p.net)
                if (
                    is_ground_like_net(p.net)
                    or is_power_or_supply_net(p.net)
                    or (net and (net.is_ground or net.is_power))
                ):
                    by_net[p.net].append(to_polygon_geom(p))
            if by_net:
                self.planes[layer.name] = tuple(unary_union(polys) for polys in by_net.values())
                for plane in self.planes[layer.name]:
                    boundary = plane.boundary
                    prepare(plane)
                    if boundary is not None:
                        prepare(boundary)
                        self.boundaries[id(plane)] = boundary

    def split(self, a, b, geometry, line):
        path = LineString([a, b])
        cuts = {0.0, path.length}
        refs = (
            [self.planes.get(r, (Polygon(),)) for r in geometry.reference_layers]
            if self.planes
            else []
        )
        for group in refs:
            for ref in group:
                boundary = self.boundaries.get(id(ref))
                if boundary is None or not boundary.intersects(path):
                    continue
                parts = path.intersection(boundary)
                for point in get_coordinates(parts):
                    cuts.add(path.project(Point(point)))
        positions = sorted(cuts)
        for lo, hi in zip(positions, positions[1:], strict=False):
            if hi - lo < _TOL:
                continue
            mid = path.interpolate((lo + hi) / 2)
            missing = [group for group in refs if not any(r.covers(mid) for r in group)]
            spec = replace(line, length_mm=hi - lo)
            if missing:
                # Local return detour surrogate. Bound it for a missing/export-clipped
                # plane; never turn an absent reference into a claimed field solution.
                h = geometry.h_mm
                distances = [r.distance(mid) for group in missing for r in group if not r.is_empty]
                offset = min(5 * h, min(distances, default=5 * h))
                fraction = len(missing) / len(geometry.reference_layers)
                ratio = 1 + fraction * (math.hypot(h, offset) / h - 1)
                wider = replace(
                    geometry,
                    h_mm=h * ratio,
                    b_mm=geometry.b_mm * ratio if geometry.b_mm else None,
                    h1_mm=geometry.h1_mm * ratio if geometry.h1_mm else None,
                    h2_mm=geometry.h2_mm * ratio if geometry.h2_mm else None,
                )
                z, eps = wider.z0(spec.width_mm)
                spec = replace(spec, z0_ohm=z, eps_eff=eps, h_mm=wider.h_mm)
            yield Span(
                path.interpolate(lo).coords[0],
                path.interpolate(hi).coords[0],
                geometry,
                spec,
                bool(missing),
            )


def corner_capacitance(first, second):
    """Unmitered bend: excess strip area as a fraction of quasi-static C per length."""
    if first.geometry.layer != second.geometry.layer:
        return 0.0
    cosine = np.clip(first.direction @ second.direction, -1, 1)
    if cosine > 1 - 1e-9:
        return 0.0
    w = min(first.line.width_mm, second.line.width_mm)
    excess = 0.5 * w * min(2.0, math.tan(0.5 * math.acos(cosine))) * 1e-3
    return excess * math.sqrt(first.line.eps_eff) / (first.line.z0_ohm * C0)


def chain_elements(items):
    """Flatten a single-ended leg, keeping taps as nested two-port trees."""
    out = []
    for item in items:
        if isinstance(item, Span):
            out.append(("line", item.line))
        elif item[0] == "barrel":
            out.extend(via_elements(item[1]))
        else:
            out.append(item)
    return out


def _common_section(a, b, length, gap):
    """Positive characteristic matrix; use its eigenbasis, not the P leg twice.

    In the symmetric limit this is exactly the edge-coupled odd/even formula.
    For unequal widths the symmetric congruence preserves the uncoupled diagonal
    in the limit of large spacing. Project modal loss and delay by energy weights.
    """
    p, n = a.line, b.line
    w = (p.width_mm + n.width_mm) / 2
    even, odd, *_ = a.geometry.coupled(w, gap)
    nominal, _ = a.geometry.z0(w)
    basis = MIX[:2, :2]
    if replace(p, length_mm=length) == replace(n, length_mm=length):
        specs = [replace(p, z0_ohm=z, length_mm=length) for z in (odd, even)]
    else:
        d = np.sqrt([p.z0_ohm / nominal, n.z0_ohm / nominal])
        zc = (basis.T @ np.diag([odd, even]) @ basis) * np.outer(d, d)
        z0, vecs = np.linalg.eigh(zc)
        basis = vecs.T
        specs = []
        for z, (u, v) in zip(z0, basis**2, strict=True):
            specs.append(
                replace(
                    p,
                    length_mm=length,
                    z0_ohm=float(z),
                    eps_eff=float((u * math.sqrt(p.eps_eff) + v * math.sqrt(n.eps_eff)) ** 2),
                    width_mm=float(1 / (u / p.width_mm + v / n.width_mm)),
                )
            )
    return PairSection(tuple([("line", s)] for s in specs), basis)


def _overlaps(p_items, n_items):
    """Directed, same-layer parallel overlap, indexed by physical location."""
    indices = [j for j, b in enumerate(n_items) if isinstance(b, Span) and not b.void]
    tree = STRtree([LineString([n_items[j].start, n_items[j].end]) for j in indices])
    max_width = max((n_items[j].line.width_mm for j in indices), default=0)
    for i, a in enumerate(p_items):
        if not isinstance(a, Span) or a.void:
            continue
        candidates = []
        query = LineString([a.start, a.end])
        reach = 5 * a.line.h_mm + (a.line.width_mm + max_width) / 2
        for k in tree.query(query, predicate="dwithin", distance=reach):
            j = indices[k]
            b = n_items[j]
            if a.geometry.layer != b.geometry.layer or a.direction @ b.direction < 1 - 1e-9:
                continue
            diff = np.subtract(b.start, a.start)
            offset = float(diff @ a.direction)
            distance = float(np.linalg.norm(diff - offset * a.direction))
            gap = distance - (a.line.width_mm + b.line.width_mm) / 2
            if not 0 < gap < 5 * a.line.h_mm:
                continue
            lo, hi = max(0, offset), min(a.line.length_mm, offset + b.line.length_mm)
            if hi - lo > _TOL:
                candidates.append((lo, gap, j, hi, offset))
        for lo, gap, j, hi, offset in sorted(candidates):
            yield i, j, lo, lo - offset, hi - lo, gap


def pair_sections(positive, negative):
    """Partition two ordered paths exactly once, preserving tap and bend locations."""
    sections = []
    legs = positive, negative
    current = [0, 0]
    consumed = [0.0, 0.0]

    def physical(side, stop, to):
        items = legs[side]
        start = current[side]
        chunk = []
        if start < stop and consumed[side]:
            item = items[start]
            remain = item.line.length_mm - consumed[side]
            if remain > _TOL:
                chunk.append(("line", replace(item.line, length_mm=remain)))
            start += 1
        chunk.extend(items[start:stop])
        length = to - (consumed[side] if stop == current[side] else 0)
        if length > _TOL:
            chunk.append(("line", replace(items[stop].line, length_mm=length)))
        return chunk

    def append_physical(p, n):
        # Preserve previously supported identical, paired barrel coupling. Different
        # return cages and stubs must remain on their respective physical legs.
        def barrel(x):
            return not isinstance(x, Span) and x[0] == "barrel"

        def same_barrel(a, b):
            return (
                a.pair_pitch_mm == b.pair_pitch_mm
                and a.stub_planes_mm == b.stub_planes_mm
                and a.entry_stub_planes_mm == b.entry_stub_planes_mm
                and a.stub_tan_delta == b.stub_tan_delta
                and a.stub_return_radius_mm == b.stub_return_radius_mm
                and a.entry_stub_return_radius_mm == b.entry_stub_return_radius_mm
                and a.stub_tip_er == b.stub_tip_er
                and a.entry_stub_tip_er == b.entry_stub_tip_er
                and len(a.spans_mm) == len(b.spans_mm)
                and len(a.returns_mm) == len(b.returns_mm)
                and np.allclose(
                    [
                        a.drill_mm,
                        a.pad_mm,
                        a.antipad_mm,
                        a.stub_mm,
                        a.entry_stub_mm,
                        a.er,
                        a.plating_mm,
                        *a.spans_mm,
                        *a.returns_mm,
                    ],
                    [
                        b.drill_mm,
                        b.pad_mm,
                        b.antipad_mm,
                        b.stub_mm,
                        b.entry_stub_mm,
                        b.er,
                        b.plating_mm,
                        *b.spans_mm,
                        *b.returns_mm,
                    ],
                    rtol=1e-6,
                    atol=1e-6,
                )
            )

        ip = [k for k, x in enumerate(p) if barrel(x)]
        inn = [k for k, x in enumerate(n) if barrel(x)]
        u = v = 0
        if len(ip) == len(inn):
            for i, j in zip(ip, inn, strict=True):
                _, spec, xy = p[i]
                _, other, yx = n[j]
                pitch = math.dist(xy, yx)
                if not same_barrel(spec, other) or not 0 < pitch < 5 * spec.pad_mm:
                    continue
                if i > u or j > v:
                    sections.append(PairSection((chain_elements(p[u:i]), chain_elements(n[v:j]))))
                coupled = replace(spec, pair_pitch_mm=pitch)
                sections.append(
                    PairSection(tuple(via_elements(coupled, mode) for mode in (-1, 1)), MIX[:2, :2])
                )
                u, v = i + 1, j + 1
        if u < len(p) or v < len(n):
            sections.append(PairSection((chain_elements(p[u:]), chain_elements(n[v:]))))

    for i, j, a, b, length, gap in _overlaps(*legs):
        if i < current[0] or j < current[1]:
            continue
        shift = max(
            0.0,
            consumed[0] - a if i == current[0] else 0.0,
            consumed[1] - b if j == current[1] else 0.0,
        )
        if length - shift <= _TOL:
            continue
        append_physical(physical(0, i, a + shift), physical(1, j, b + shift))
        sections.append(_common_section(positive[i], negative[j], length - shift, gap))
        current[:] = i, j
        consumed[:] = a + length, b + length
    append_physical(physical(0, len(positive), 0), physical(1, len(negative), 0))
    return sections
