"""Independent, conditional two-terminal DC copper self-heating estimate.

This complements the uniform-trace width screen. It never edits that result.
Only the indicated layer conducts. Both electrical contacts are equipotential.
With constant rho and k, harmonic potential u and voltage span V, the excess
temperature u*(V-u)/(2*rho*k) solves -k Laplacian(T) = |grad u|^2/rho with
insulated edges and equal-temperature pads. Making one end adiabatic gives
u*(2*V-u)/(2*rho*k). Neither condition predicts the pad temperatures themselves.
"""

from __future__ import annotations

import math

import numpy as np
import shapely as sh
from scipy import ndimage, sparse
from scipy.sparse.linalg import spsolve

# Declared engineering scenarios, not measured material or ambient properties.
_RHO_OHM_M = 2.3e-8
_K_W_MK = 380.0
_MAX_CELLS = 300_000


def _mesh_window(island, start, end, fine_pitch):
    """Choose a common local domain without clipping either terminal."""
    # Cropping only discards available parallel copper. Never connect cells
    # through a hole, a nearby layer, or the axis-aligned bounds of a land.
    if not math.isfinite(fine_pitch) or fine_pitch <= 0.0:
        raise ValueError("fine_pitch must be positive and finite.")
    if island.is_empty or start.is_empty or end.is_empty:
        return None, False
    a, b, c, d = sh.union_all([start, end]).bounds
    margin = max(c - a, d - b)
    left, bottom, right, top = island.bounds

    def bounds(pad):
        return (max(left, a - pad), max(bottom, b - pad), min(right, c + pad), min(top, d + pad))

    def fits(pad):
        x0, y0, x1, y1 = bounds(pad)
        return math.ceil((x1 - x0) / fine_pitch) * math.ceil((y1 - y0) / fine_pitch) <= _MAX_CELLS

    if fits(margin):
        return bounds(margin), False
    # Both pitches must use the same insulated cut. Never shrink the contact
    # envelope, relax the pitch, or add boundary conductance to force a solve.
    if not fits(0):
        return None, True
    low, high = 0.0, margin
    for _ in range(32):
        middle = (low + high) / 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return bounds(low), True


def _resistance_squares(island, start, end, pitch, window):
    """Four-neighbour resistor grid. No corner conduction or partial boundary cells."""
    if window is None:
        return dict(pitch_mm=pitch, reason="contact extent outside resource limits")
    x0, y0, x1, y1 = window
    nx, ny = math.floor((x1 - x0) / pitch), math.floor((y1 - y0) / pitch)
    if min(nx, ny) < 1 or nx * ny > _MAX_CELLS:
        return dict(pitch_mm=pitch, reason="mesh extent outside resource limits")
    x, y = np.meshgrid(x0 + pitch * (np.arange(nx) + 0.5), y0 + pitch * (np.arange(ny) + 0.5))
    # An inscribed grid cell must fit even along an oblique edge. Enclose
    # each square in a circle and compensate for polygonal circle chords.
    radius = pitch / math.sqrt(2) / math.cos(math.pi / 64)

    def inside(shape):
        core = shape.buffer(-radius, quad_segs=16)
        sh.prepare(core)
        return sh.contains_xy(core, x, y)

    occupied = inside(island)
    source, sink = occupied & inside(start), occupied & inside(end)
    labels, _ = ndimage.label(occupied)
    common = np.intersect1d(labels[source], labels[sink])
    if not common.size or np.any(source & sink):
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")
    occupied &= np.isin(labels, common)
    index = np.full(occupied.shape, -1, dtype=np.int64)
    count = int(occupied.sum())
    index[occupied] = np.arange(count)
    left = np.concatenate((index[:, :-1].ravel(), index[:-1].ravel()))
    right = np.concatenate((index[:, 1:].ravel(), index[1:].ravel()))
    valid = (left >= 0) & (right >= 0)
    edges = (left[valid], right[valid])
    adjacency = sparse.coo_matrix((np.ones(int(valid.sum())), edges), shape=(count, count)).tocsr()
    lap = sparse.csgraph.laplacian(adjacency + adjacency.T).tocsr()
    u = source[occupied].astype(float)
    free = ~(source | sink)[occupied]
    if free.any():
        u[free] = spsolve(lap[free][:, free], -(lap @ u)[free])
    flux = lap @ u
    inflow = float(flux[source[occupied]].sum())
    residual = float(np.abs(flux[free]).sum())
    if not (math.isfinite(inflow) and inflow > 0 and residual < 1e-6 * inflow):
        return dict(pitch_mm=pitch, reason="DC solve did not conserve current")
    return dict(
        pitch_mm=pitch,
        cells=count,
        squares=round(1 / inflow, 9),
        source_cells=int(source[occupied].sum()),
        sink_cells=int(sink[occupied].sum()),
        relative_residual=round(residual / inflow, 12),
    )


def local_heating(island, start, end, *, demand_a, copper_um, rise_c):
    """Estimate incremental Joule heating in the short span, never full-board rise."""
    if not math.isfinite(copper_um) or copper_um <= 0.0:
        raise ValueError("copper_um must be positive and finite.")
    if not math.isfinite(demand_a) or demand_a < 0.0:
        raise ValueError("demand_a must be non-negative and finite.")
    if not math.isfinite(rise_c) or rise_c <= 0.0:
        raise ValueError("rise_c must be positive and finite.")
    pitches = (0.1, 0.05)
    window, limited = _mesh_window(island, start, end, min(pitches))
    meshes = [_resistance_squares(island, start, end, pitch, window) for pitch in pitches]
    result = dict(
        window_mm=window,
        budget_limited=limited,
        model="two-terminal DC sheet; insulating edges; constant copper properties",
        scope="Increment above contacts only. No via credit, board/ambient, terminal heat, "
        "simultaneous paths, AC loss, contact resistance or package model.",
        meshes=meshes,
        resistivity_ohm_m=_RHO_OHM_M,
        conductivity_w_mk=_K_W_MK,
        demand_a=demand_a,
        copper_um=copper_um,
        rise_limit_c=rise_c,
        status="unchecked",
    )
    if any("squares" not in m for m in meshes):
        return result
    for mesh in meshes:
        resistance = mesh["squares"] * _RHO_OHM_M / (copper_um * 1e-6)
        v = resistance * demand_a
        two = v**2 / (8 * _RHO_OHM_M * _K_W_MK)
        mesh.update(
            resistance_mohm=round(1000 * resistance, 6),
            drop_mv=round(1000 * v, 5),
            loss_mw=round(1000 * v * demand_a, 5),
            equal_pad_rise_c=round(two, 6),
            one_sink_rise_c=round(4 * two, 6),
        )
    worst = max(m["one_sink_rise_c"] for m in meshes)
    result.update(
        one_sink_margin_c=round(rise_c - worst, 6),
        equal_pad_margin_c=round(rise_c - worst / 4, 6),
        status="review" if worst / 4 < rise_c else "blocked",
        required_boundary="one_fixed_pad" if worst < rise_c else "both_pads_fixed",
    )
    return result
