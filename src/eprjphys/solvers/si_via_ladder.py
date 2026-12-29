"""Axisymmetric pad fringes, annular radial transmission line and open barrel stubs."""

import math
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np
from scipy.optimize import brentq
from scipy.spatial import cKDTree
from shapely.geometry import Point

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.net_classification import is_ground_like_net

from .si_chain import chain_abcd
from .si_chain import plate_impedance as plate_impedance
from .si_chain import radial_cells as radial_cells
from .si_line_rlgc import C0, MU0, LineSpec, modal_network, scattering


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
    stub_return_radius_mm: float | None = None
    entry_stub_return_radius_mm: float | None = None
    stub_tip_er: float = 1.0
    entry_stub_tip_er: float = 1.0
    # Per-copper-level local reference plane flags along the active signal span
    # (len == len(spans_mm) + 1). None preserves synthetic/standalone ViaSpec
    # behavior where every level is treated as a plane crossing.
    plane_crossings: tuple[bool, ...] | None = None

    def __post_init__(self):
        if (
            not 0 < self.drill_mm <= self.pad_mm < self.antipad_mm
            or not self.spans_mm
            or not all(math.isfinite(h) and h > 0 for h in self.spans_mm)
            or not all(math.isfinite(h) and h >= 0 for h in (self.stub_mm, self.entry_stub_mm))
            or not 0 <= self.stub_tan_delta <= 0.12
            or not math.isfinite(self.er)
            or self.er < 1
            or not math.isfinite(self.antipad_mm)
            or not math.isfinite(self.plating_mm)
            or self.plating_mm <= 0
            or any(not math.isfinite(r) or r <= 0 for r in self.returns_mm)
            or (self.pair_pitch_mm is not None and not 0 < self.pair_pitch_mm < math.inf)
            or not 1 <= self.stub_tip_er < math.inf
            or not 1 <= self.entry_stub_tip_er < math.inf
            or any(
                r is not None and not self.antipad_mm / 2 <= r < math.inf
                for r in (self.stub_return_radius_mm, self.entry_stub_return_radius_mm)
            )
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
        if self.plane_crossings is not None and len(self.plane_crossings) != len(self.spans_mm) + 1:
            raise ValueError("plane_crossings must match copper levels along spans_mm")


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
            (v.x_mm, v.y_mm, v.start_layer, v.end_layer, v.net, v.pad_mm, v.drill_mm)
            for v in board.vias
            if ground(v.net)
        ]
        # A plated pin bridges all layers. A real barrel at the same
        # coordinate takes precedence, even when on a different net.
        for pad in board.pads:
            xy = pad.x_mm, pad.y_mm
            if xy not in existing and pad.plated and pad.drill_mm > 0 and ground(pad.net):
                self.spans.append(
                    (*xy, None, None, pad.net, min(pad.width_mm, pad.height_mm), pad.drill_mm)
                )
                existing.add(xy)
        self.tree = cKDTree([v[:2] for v in self.spans]) if self.spans else None

    def _references(self):
        if self._reference_copper is None:
            from .xs_field_2d import ReferenceCopperIndex

            self._reference_copper = ReferenceCopperIndex(self._board)
        return self._reference_copper

    def antipad_diameter(self, via, start, end):
        """Use the median measured padstack aperture, with the legacy fallback for raw pours."""
        copper = self._references()
        diameters = []
        for layer, level in self.z.items():
            if start <= level <= end:
                d = copper.circular_opening_mm(layer, via.x_mm, via.y_mm)
                if d is not None and d > via.pad_mm:
                    diameters.append(d)
        return float(np.median(diameters)) if diameters else via.pad_mm + 0.3

    def stub_planes(self, via, tap, tip, antipad_mm):
        """Find local reference copper outside the antipad, not just copper layer names."""
        if tap == tip or not self._board.polygons:
            return ()
        copper = self._references()
        ring = Point(via.x_mm, via.y_mm).buffer(antipad_mm / 2 + via.plating_m * 1e3).boundary
        offsets = []
        for layer, level in self.z.items():
            if not (tap < level <= tip or tip <= level < tap):
                continue
            if copper.covering_by_net(layer, ring):
                offsets.append(abs(level - tap))
        return tuple(sorted(offsets))

    def _bridge_planes(self, net, via, a, b, antipad_mm):
        """The return cage can start at the first reference, below the signal pad."""
        copper = self._references()
        ring = Point(via.x_mm, via.y_mm).buffer(antipad_mm / 2 + via.plating_m * 1e3).boundary
        sheets = {}
        for layer, level in self.z.items():
            if level in (a, b):
                continue
            plane = copper.covering_by_net(layer, ring).get(net)
            if plane is not None:
                sheets[level] = plane
        if len(sheets) < 2:
            return {}
        # Include equally close references on both sides of a buried signal.
        selected = {level for level in sheets if a < level < b}
        for tap in (a, b):
            nearest = min(abs(tap - level) for level in sheets)
            selected.update(level for level in sheets if abs(tap - level) <= nearest + 1e-9)
        return {level: sheets[level] for level in selected} if len(selected) > 1 else {}

    def radii(self, via, a, b, antipad_mm):
        if self.tree is None:
            return ()
        radii = []
        references = {}
        # Query a slightly larger square and keep the original exact radial
        # and plated-span tests, including points exactly on the 3 mm circle.
        for i in self.tree.query_ball_point((via.x_mm, via.y_mm), 3.000001, p=math.inf):
            x, y, start, end, net, pad, _ = self.spans[i]
            r = math.hypot(x - via.x_mm, y - via.y_mm)
            if not 0 < r <= 3:
                continue
            if start is not None and (
                min(self.z.get(start, b), self.z.get(end, b)) > a
                or max(self.z.get(start, a), self.z.get(end, a)) < b
            ):
                if start not in self.z or end not in self.z:
                    continue
                if net not in references:
                    references[net] = self._bridge_planes(net, via, a, b, antipad_mm)
                refs = references[net]
                low, high = sorted((self.z[start], self.z[end]))
                if not refs or low > min(refs) or high < max(refs):
                    continue
                land = Point(x, y).buffer(pad / 2).boundary
                if not all(plane.intersects(land) for plane in refs.values()):
                    continue
            radii.append(r)
        return tuple(sorted(radii)[:12])

    def stub_return_radius(self, via, tap, tip, planes, aperture):
        """Equivalent outer radius from the log energy of the local return bundle."""
        if not planes:
            return None
        if self.tree is None:
            return aperture
        direction = math.copysign(1.0, tip - tap)
        low, high = sorted((tap + direction * planes[0], tap + direction * planes[-1]))
        ring = Point(via.x_mm, via.y_mm).buffer(aperture + via.plating_m * 1e3).boundary
        reference = self._references()
        sheets = [
            reference.covering_by_net(name, ring)
            for name, level in self.z.items()
            if low - 1e-9 <= level <= high + 1e-9 and abs(level - tap) in planes
        ]
        by_net = {}
        for i in self.tree.query_ball_point((via.x_mm, via.y_mm), 3.000001):
            x, y, start, end, net, pad, drill = self.spans[i]
            if start is not None:
                if start not in self.z or end not in self.z:
                    continue
                lo, hi = sorted((self.z[start], self.z[end]))
                if lo > low + 1e-9 or hi < high - 1e-9 or hi == lo:
                    continue
            dx, dy = x - via.x_mm, y - via.y_mm
            distance = math.hypot(dx, dy)
            if distance > aperture and drill > 0:
                land = Point(x, y).buffer(pad / 2).boundary
                if sheets and all(net in sheet and sheet[net].intersects(land) for sheet in sheets):
                    by_net.setdefault(net, []).append((distance, dx, dy, drill / 2))
        candidates = []
        for group in by_net.values():
            ring = np.asarray(sorted(group)[:12])
            if len(ring) < 2:
                continue
            angles = np.sort(np.arctan2(ring[:, 2], ring[:, 1]))
            if np.diff(np.r_[angles, angles[0] + 2 * math.pi]).max() > math.pi + 1e-8:
                continue  # One-sided stitching does not form a coaxial cage.
            pairs = np.linalg.norm(ring[:, None, 1:3] - ring[None, :, 1:3], axis=2)
            np.fill_diagonal(pairs, ring[:, 3])
            if np.all(pairs > 0):
                # R_eq = GMD(signal, returns)^2 / GMR(returns).
                candidates.append(math.exp(2 * np.log(ring[:, 0]).mean() - np.log(pairs).mean()))
        return max(aperture, min(candidates, default=aperture))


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
    ordered_levels = sorted(
        ((lvl, name) for name, lvl in z.items() if a <= lvl <= b),
        key=lambda item: item[0],
    )
    lengths = tuple(
        float(np.diff([lvl for lvl, _ in ordered_levels])[i])
        for i in range(len(ordered_levels) - 1)
    )
    ers = [s.permittivity for s in board.stackup if s.kind == "dielectric" and s.permittivity]
    losses = [
        s.loss_tangent
        for s in board.stackup
        if s.kind == "dielectric" and s.loss_tangent is not None
    ]
    left, right = a - start, end - b
    antipad = kwargs.pop("antipad_mm", None)
    if antipad is None:
        antipad = returns.antipad_diameter(via, start, end)
    crossings = None
    if board.polygons and returns._references().has_any():
        ring = Point(via.x_mm, via.y_mm).buffer(antipad / 2 + via.plating_m * 1e3).boundary
        ref_idx = returns._references()
        crossings = tuple(bool(ref_idx.covering_by_net(name, ring)) for _, name in ordered_levels)
    radii = returns.radii(via, a, b, antipad)
    left_planes = returns.stub_planes(via, a, start, antipad)
    right_planes = returns.stub_planes(via, b, end, antipad)
    left_radius = returns.stub_return_radius(via, a, start, left_planes, antipad / 2)
    right_radius = returns.stub_return_radius(via, b, end, right_planes, antipad / 2)
    er = sum(ers) / len(ers) if ers else 4.2
    left_er = 1.0 if start == min(z.values()) else er
    right_er = 1.0 if end == max(z.values()) else er
    if z[entry] > z[exit_layer]:
        lengths = lengths[::-1]
        if crossings is not None:
            crossings = crossings[::-1]
        left, right = right, left
        left_planes, right_planes = right_planes, left_planes
        left_radius, right_radius = right_radius, left_radius
        left_er, right_er = right_er, left_er
    return ViaSpec(
        via.drill_mm,
        via.pad_mm,
        antipad,
        lengths,
        right,
        left,
        er,
        tuple(radii),
        plating_mm=via.plating_m * 1e3,
        stub_planes_mm=kwargs.pop("stub_planes_mm", right_planes),
        entry_stub_planes_mm=kwargs.pop("entry_stub_planes_mm", left_planes),
        stub_return_radius_mm=kwargs.pop("stub_return_radius_mm", right_radius),
        entry_stub_return_radius_mm=kwargs.pop("entry_stub_return_radius_mm", left_radius),
        stub_tip_er=kwargs.pop("stub_tip_er", right_er),
        entry_stub_tip_er=kwargs.pop("entry_stub_tip_er", left_er),
        stub_tan_delta=kwargs.pop("stub_tan_delta", sum(losses) / len(losses) if losses else 0.002),
        plane_crossings=kwargs.pop("plane_crossings", crossings),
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


@lru_cache(maxsize=1024)
def _fringe_half(barrel, pad, aperture, radius, er, height, tip_er):
    from .xs_field_2d import via_fringe_half_f

    return via_fringe_half_f(
        barrel, pad, aperture, radius, er, height, tip_er=tip_er, return_bulk=True
    )


def _stub_parameters(spec, entry, coupling=0.0):
    """One source of line and excess fringe parameters for S, SPICE and reporting."""
    if entry:
        length, offsets = spec.entry_stub_mm, spec.entry_stub_planes_mm
        radius, tip_er = spec.entry_stub_return_radius_mm, spec.entry_stub_tip_er
    else:
        length, offsets = spec.stub_mm, spec.stub_planes_mm
        radius, tip_er = spec.stub_return_radius_mm, spec.stub_tip_er
    aperture = spec.antipad_mm / 2
    if not offsets:
        radius = aperture
    elif radius is None:
        # A standalone ViaSpec may only supply radii. Approximate a regular
        # N-wire cage of equal drill size (GMR^N = N * a * R^(N-1)), including N=1 two-wire return.
        n = len(spec.returns_mm)
        radius = aperture
        if n >= 1:
            r = math.exp(sum(map(math.log, spec.returns_mm)) / n)
            radius = max(aperture, r * (2 * r / (n * spec.drill_mm)) ** (1 / n))
    z0 = MU0 * C0 / (2 * math.pi * math.sqrt(spec.er)) * math.log(2 * radius / spec.drill_mm)

    def half(height):
        return _fringe_half(
            spec.drill_mm / 2,
            spec.pad_mm / 2,
            aperture,
            max(aperture, round(radius, 10)),
            spec.er,
            round(height, 9),
            tip_er if height == 0 else spec.er,
        )

    loads = []
    for i, offset in enumerate(offsets):
        left = (offset - offsets[i - 1]) / 2 if i else offset
        right = (offsets[i + 1] - offset) / 2 if i + 1 < len(offsets) else length - offset
        cl, bulk_l = half(left)
        cr, bulk_r = half(right)
        capacitance = cl + cr
        loss = spec.stub_tan_delta * (bulk_l + bulk_r) / capacitance if capacitance else 0.0
        loads.append((offset, capacitance * (1 - coupling), loss))
    return length, z0 * (1 + coupling), loads, radius


def via_elements(spec, mode=0):
    """List of series, shunt, radial and unterminated line primitives."""
    k = min(0.45, 0.35 * spec.pad_mm / spec.pair_pitch_mm) if spec.pair_pitch_mm else 0
    c = pad_capacitance(spec) * (1 - mode * k)
    l_per_m = MU0 / (2 * math.pi) * math.log(spec.antipad_mm / spec.drill_mm) * (1 + mode * k)
    result = []

    def stub(entry):
        length, z0, loads, _ = _stub_parameters(spec, entry, mode * k)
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
        if not loads:
            result.append(("stub", line))
            return
        # Use the same open tap tree for S, time-domain and compact SPICE.
        branch = []
        start = 0.0
        for offset, load, loss in loads:
            branch.append(("line", replace(line, length_mm=offset - start)))
            if load > 0:
                branch.append(("fringe", (load, loss)) if loss else ("cap", load))
            start = offset
        if start < length:
            branch.append(("line", replace(line, length_mm=length - start)))
        result.append(("tap", tuple(branch)))

    stub(True)
    if spec.plane_crossings is None:
        result.append(("cap", c))
        for h in spec.spans_mm:
            result.extend([("ind", h * 0.001 * l_per_m), ("plate", (spec, h)), ("cap", c)])
    else:
        # Only insert antipad capacitances at copper levels with actual local reference copper
        # (plus small pad self-fringe at signal entry/exit pads) and radial plate cavities
        # across dielectric spans bounded on both sides by actual reference planes!
        c_pad_only = 0.25 * c
        result.append(("cap", c if spec.plane_crossings[0] else c_pad_only))
        # Group consecutive spans between active reference planes so a cavity bounded by two
        # real reference planes separated by an empty signal layer still forms one cavity.
        active_indices = [idx for idx, flag in enumerate(spec.plane_crossings) if flag]
        cavity_between: dict[int, float] = {}
        for p_lo, p_hi in zip(active_indices, active_indices[1:], strict=False):
            cav_h = float(sum(spec.spans_mm[p_lo:p_hi]))
            # Stamp the radial return-plane transition at the midpoint span or split evenly
            n_sub = p_hi - p_lo
            for sub_i in range(p_lo, p_hi):
                cavity_between[sub_i] = cav_h / n_sub
        for idx, h in enumerate(spec.spans_mm):
            result.append(("ind", h * 0.001 * l_per_m))
            if idx in cavity_between:
                result.append(("plate", (spec, cavity_between[idx])))
            is_end = idx == len(spec.spans_mm) - 1
            if spec.plane_crossings[idx + 1]:
                result.append(("cap", c))
            elif is_end:
                result.append(("cap", c_pad_only))
    stub(False)
    return result


def via_abcd(f_hz, spec, mode=0):
    f = np.asarray(f_hz, float)
    return chain_abcd(f.ravel(), via_elements(spec, mode)).reshape(*f.shape, 2, 2)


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
        for offset, c, _loss in reversed(loads):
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
    resonances, loading, lines = [], {}, {}
    for side in ("entry", "exit"):
        size, z0, loads, radius = _stub_parameters(spec, side == "entry")
        if size:
            resonances.append(_stub_resonance(size, loads, spec.er, z0))
            loading[side] = [
                dict(offset_mm=x, capacitance_f=cap, tan_delta=loss) for x, cap, loss in loads
            ]
            lines[side] = dict(z0_ohm=z0, return_radius_mm=radius, tan_delta=spec.stub_tan_delta)
    return {
        **tags("via_ladder", "estimate", "Annular fringe and radial TEM model"),
        "pad_capacitance_f": c,
        "antipad_mm": spec.antipad_mm,
        "radial_accuracy": tags("radial_plate")["accuracy"],
        "return_count": len(spec.returns_mm),
        "warnings": [] if spec.returns_mm else ["open_return_no_bridge"],
        "stub_mm": length,
        "stub_loads": loading,
        "stub_lines": lines,
        "resonance_hz": min(resonances, default=None),
    }


def backdrill(spec):
    return replace(
        spec,
        stub_mm=0,
        entry_stub_mm=0,
        stub_planes_mm=(),
        entry_stub_planes_mm=(),
        stub_return_radius_mm=None,
        entry_stub_return_radius_mm=None,
    )
