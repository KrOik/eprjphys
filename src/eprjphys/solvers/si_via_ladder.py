"""Axisymmetric pad fringes, annular radial transmission line and open barrel stubs."""

import math
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np
from scipy.optimize import brentq
from scipy.spatial import cKDTree
from shapely.geometry import Point
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.net_classification import is_ground_like_net

from .si_line_rlgc import C0, MU0, LineSpec, line_abcd, modal_network, scattering, series, shunt

EPS0 = 1 / (MU0 * C0**2)


@dataclass(frozen=True)
class ViaSpec:
    drill_mm: float = 0.25
    pad_mm: float = 0.5
    antipad_mm: float = 0.8
    spans_mm: tuple[float, ...] = (1.6,)
    stub_mm: float = 0
    entry_stub_mm: float = 0
    er: float = 4.2
    returns_mm: tuple[float, ...] = ()
    pair_pitch_mm: float | None = None
    plating_mm: float = 0.02
    # Measured outwards from each signal tap, including a reference at the tip.
    stub_planes_mm: tuple[float, ...] = ()
    entry_stub_planes_mm: tuple[float, ...] = ()
    stub_tan_delta: float = 0.002

    def __post_init__(self):
        if (
            not 0 < self.drill_mm <= self.pad_mm < self.antipad_mm
            or not self.spans_mm
            or not all(math.isfinite(h) and h > 0 for h in self.spans_mm)
            or not all(math.isfinite(h) and h >= 0 for h in (self.stub_mm, self.entry_stub_mm))
            or not 0 <= self.stub_tan_delta <= 0.12
            or not math.isfinite(self.er)
            or self.er < 1
            or self.plating_mm <= 0
        ):
            raise ValueError("Invalid via dimensions")
        for length, offsets in (
            (self.stub_mm, self.stub_planes_mm),
            (self.entry_stub_mm, self.entry_stub_planes_mm),
        ):
            previous = 0
            for offset in offsets:
                if not previous < offset <= length:
                    raise ValueError("Stub planes must be strictly increasing within the stub")
                previous = offset


class ReturnIndex:
    """Index plated reference connections once per board study."""

    def __init__(self, board):
        self._board = board
        self._reference_copper = None
        self.z = {}
        depth = 0
        for layer in board.ordered_stackup():
            if layer.kind == "copper":
                self.z[layer.name] = depth + layer.thickness_m * 500
            depth += layer.thickness_m * 1e3

        def ground(net):
            return is_ground_like_net(net) or (net in board.nets and board.nets[net].is_ground)

        existing = {(v.x_mm, v.y_mm) for v in board.vias}
        self.spans = [
            (v.x_mm, v.y_mm, v.start_layer, v.end_layer) for v in board.vias if ground(v.net)
        ]
        # A plated pin bridges all layers. A real barrel at the same
        # coordinate takes precedence, even when on a different net.
        for pad in board.pads:
            xy = pad.x_mm, pad.y_mm
            if xy not in existing and pad.plated and pad.drill_mm > 0 and ground(pad.net):
                self.spans.append((*xy, None, None))
                existing.add(xy)
        self.tree = cKDTree([v[:2] for v in self.spans]) if self.spans else None

    def stub_planes(self, via, tap, tip, antipad_mm):
        """Find local reference copper outside the antipad, not just copper layer names."""
        if tap == tip or not self._board.polygons:
            return ()
        if self._reference_copper is None:
            from .xs_field_2d import ReferenceCopperIndex

            self._reference_copper = ReferenceCopperIndex(self._board)
        ring = Point(via.x_mm, via.y_mm).buffer(antipad_mm / 2 + via.plating_m * 1e3).boundary
        offsets = []
        for layer, level in self.z.items():
            if not (tap < level <= tip or tip <= level < tap):
                continue
            hits = self._reference_copper.query_intersecting(layer, ring)
            if hits and (hits[0] if len(hits) == 1 else unary_union(hits)).covers(ring):
                offsets.append(abs(level - tap))
        return tuple(sorted(offsets))

    def radii(self, via, a, b):
        if self.tree is None:
            return ()
        radii = []
        # Query a slightly larger square and keep the original exact radial
        # and plated-span tests, including points exactly on the 3 mm circle.
        for i in self.tree.query_ball_point((via.x_mm, via.y_mm), 3.000001, p=math.inf):
            x, y, start, end = self.spans[i]
            if start is not None and (
                min(self.z.get(start, b), self.z.get(end, b)) > a
                or max(self.z.get(start, a), self.z.get(end, a)) < b
            ):
                continue
            r = math.hypot(x - via.x_mm, y - via.y_mm)
            if 0 < r <= 3:
                radii.append(r)
        return tuple(sorted(radii)[:12])


def via_from_board(
    board, via, entry, exit_layer, backdrill_to_layer=None, *, returns=None, **kwargs
):
    returns = returns if returns is not None else ReturnIndex(board)
    z = returns.z
    start, end = sorted([z[via.start_layer], z[via.end_layer]])
    a, b = sorted([z[entry], z[exit_layer]])
    if not start <= a < b <= end:
        raise ValueError("Signal layers outside barrel")
    if backdrill_to_layer:
        cut = z[backdrill_to_layer]
        if start <= cut <= a:
            start = cut
        elif b <= cut <= end:
            end = cut
        else:
            raise ValueError("Backdrill intersects signal path or outside via")
    radii = returns.radii(via, a, b)
    lengths = tuple(np.diff(sorted(x for x in z.values() if a <= x <= b)))
    ers = [s.permittivity for s in board.stackup if s.kind == "dielectric" and s.permittivity]
    losses = [
        s.loss_tangent
        for s in board.stackup
        if s.kind == "dielectric" and s.loss_tangent is not None
    ]
    left, right = a - start, end - b
    antipad = kwargs.pop("antipad_mm", via.pad_mm + 0.3)
    left_planes = returns.stub_planes(via, a, start, antipad)
    right_planes = returns.stub_planes(via, b, end, antipad)
    if z[entry] > z[exit_layer]:
        lengths = lengths[::-1]
        left, right = right, left
        left_planes, right_planes = right_planes, left_planes
    return ViaSpec(
        via.drill_mm,
        via.pad_mm,
        antipad,
        lengths,
        right,
        left,
        sum(ers) / len(ers) if ers else 4.2,
        tuple(radii),
        plating_mm=via.plating_m * 1e3,
        stub_planes_mm=kwargs.pop("stub_planes_mm", right_planes),
        entry_stub_planes_mm=kwargs.pop("entry_stub_planes_mm", left_planes),
        stub_tan_delta=kwargs.pop("stub_tan_delta", sum(losses) / len(losses) if losses else 0.002),
        **kwargs,
    )


@lru_cache(maxsize=256)
def _pad_solve(pad_mm, antipad_mm, er):
    from .xs_field_2d import axisymmetric_capacitance

    return axisymmetric_capacitance(
        pad_mm / 2, antipad_mm / 2, er, resolution=5, pad_thickness_mm=0.035
    )


def pad_capacitance(spec):
    return _pad_solve(spec.pad_mm, spec.antipad_mm, spec.er)


def radial_cells(spec, height_mm):
    """LC discretization of radial TEM equations L'=mu*h/(2pi*r), C'=eps*2pi*r/h."""
    r0 = spec.antipad_mm / 2
    # Log-average radius for the shorting boundary of the via fence.
    radius = (
        math.exp(sum(math.log(max(r0 * 1.01, r)) for r in spec.returns_mm) / len(spec.returns_mm))
        if spec.returns_mm
        else 3.0
    )
    h = height_mm * 0.001
    # Place each annular shunt at its capacitance-weighted centroid in
    # log r, where series L is uniform. End-stamping biases the whole sweep.
    rings = np.geomspace(r0, max(radius, r0 * 1.01), 13) * 0.001
    slope = MU0 * h / (2 * math.pi)
    cells = []
    tail = 0.0
    for a, b in zip(rings, rings[1:], strict=False):
        width = math.log(b / a)
        center = width / (-math.expm1(-2 * width)) - 0.5
        cells.append((tail + slope * center, EPS0 * spec.er * math.pi * (b * b - a * a) / h))
        tail = slope * (width - center)
    return [*cells, (tail, 0.0)]


def plate_impedance(f_hz, spec, height_mm):
    s = 2j * np.pi * np.asarray(f_hz)
    z = 0.002 / max(1, len(spec.returns_mm))
    for inductance, c in reversed(radial_cells(spec, height_mm)):
        z = s * inductance + z / (1 + s * c * z)
    return z


def _stub_loads(length, offsets, c, z0, er):
    """Incremental pad fringe above the distributed barrel's existing capacitance."""
    c_per_mm = 1e-3 * math.sqrt(er) / (C0 * z0)
    for i, offset in enumerate(offsets):
        # Same 35 µm foil as _pad_solve. Only the part inside the stub
        # contributes to the distributed coaxial capacitance.
        left = (offset - offsets[i - 1]) / 2 if i else offset
        right = (offsets[i + 1] - offset) / 2 if i + 1 < len(offsets) else length - offset
        overlap = min(0.0175, left) + min(0.0175, right)
        yield offset, max(0.0, c - c_per_mm * overlap)


def via_elements(spec, mode=0):
    """List of series, shunt, radial and unterminated line primitives."""
    k = min(0.45, 0.35 * spec.pad_mm / spec.pair_pitch_mm) if spec.pair_pitch_mm else 0
    c = pad_capacitance(spec) * (1 - mode * k)
    l_per_m = MU0 / (2 * math.pi) * math.log(spec.antipad_mm / spec.drill_mm) * (1 + mode * k)
    z0 = l_per_m * C0 / math.sqrt(spec.er)
    result = []

    def stub(length, offsets):
        if length <= 0:
            return
        line = LineSpec(
            length,
            z0,
            spec.er,
            math.pi * spec.drill_mm,
            spec.plating_mm,
            spec.er,
            spec.stub_tan_delta,
            "smooth",
            microstrip=False,
        )
        if not offsets:
            result.append(("stub", line))
            return
        # Use the same open tap tree for S, time-domain and compact SPICE.
        branch = []
        start = 0.0
        for offset, load in _stub_loads(length, offsets, c, z0, spec.er):
            branch.append(("line", replace(line, length_mm=offset - start)))
            if load > 0:
                branch.append(("cap", load))
            start = offset
        if start < length:
            branch.append(("line", replace(line, length_mm=length - start)))
        result.append(("tap", tuple(branch)))

    stub(spec.entry_stub_mm, spec.entry_stub_planes_mm)
    result.append(("cap", c))
    for h in spec.spans_mm:
        result.extend([("ind", h * 0.001 * l_per_m), ("plate", (spec, h)), ("cap", c)])
    stub(spec.stub_mm, spec.stub_planes_mm)
    return result


def via_abcd(f_hz, spec, mode=0):
    s = 2j * np.pi * np.asarray(f_hz)
    m = np.eye(2)
    for kind, param in via_elements(spec, mode):
        if kind == "ind":
            block = series(s * param)
        elif kind == "plate":
            block = series(plate_impedance(f_hz, *param))
        elif kind == "cap":
            block = shunt(s * param)
        else:
            t = np.eye(2)
            for component, value in param if kind == "tap" else (("line", param),):
                t = t @ (line_abcd(f_hz, value) if component == "line" else shunt(s * value))
            block = shunt(t[..., 1, 0] / t[..., 0, 0])
        m = m @ block
    return m


def via_scattering(f_hz, spec, ref=50.0):
    if spec.pair_pitch_mm:
        return modal_network(*(scattering(via_abcd(f_hz, spec, i), ref) for i in (-1, 1)))
    return scattering(via_abcd(f_hz, spec), ref)


def _stub_resonance(length, loads, er, z0):
    """First lossless input-admittance pole, propagating phase from the open end."""
    quarter_wave = C0 / (4 * length * 1e-3 * math.sqrt(er))
    if not loads:
        return quarter_wave

    def residual(f):
        phase, last = 0.0, length
        beta = 2 * math.pi * f * math.sqrt(er) * 1e-3 / C0
        for offset, c in reversed(loads):
            phase += beta * (last - offset)
            if phase >= math.pi / 2:
                return phase - math.pi / 2
            phase = math.atan(math.tan(phase) + 2 * math.pi * f * c * z0)
            last = offset
        return phase + beta * last - math.pi / 2

    return brentq(residual, 0, quarter_wave * (1 + 1e-12))


def via_summary(spec):
    length = max(spec.stub_mm, spec.entry_stub_mm)
    c = pad_capacitance(spec)
    z0 = MU0 * C0 / (2 * math.pi * math.sqrt(spec.er)) * math.log(spec.antipad_mm / spec.drill_mm)
    resonances, loading = [], {}
    for side, size, offsets in (
        ("entry", spec.entry_stub_mm, spec.entry_stub_planes_mm),
        ("exit", spec.stub_mm, spec.stub_planes_mm),
    ):
        if size:
            loads = list(_stub_loads(size, offsets, c, z0, spec.er))
            resonances.append(_stub_resonance(size, loads, spec.er, z0))
            loading[side] = [dict(offset_mm=x, capacitance_f=cap) for x, cap in loads]
    return {
        **tags("via_ladder", "estimate", "Annular fringe and radial TEM model"),
        "pad_capacitance_f": c,
        "radial_accuracy": tags("radial_plate")["accuracy"],
        "return_count": len(spec.returns_mm),
        "warnings": [] if spec.returns_mm else ["open_return_no_bridge"],
        "stub_mm": length,
        "stub_loads": loading,
        "resonance_hz": min(resonances, default=None),
    }


def backdrill(spec):
    return replace(spec, stub_mm=0, entry_stub_mm=0, stub_planes_mm=(), entry_stub_planes_mm=())
