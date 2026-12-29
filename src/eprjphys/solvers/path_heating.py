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
from scipy import sparse
from scipy.sparse.linalg import spsolve

from .cut_cell_2d import discretize_layer_cut_cells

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


def _extract_poly(geom):
    if geom.is_empty:
        return sh.Polygon()
    if isinstance(geom, (sh.Polygon, sh.MultiPolygon)):
        return geom
    parts = [
        p
        for p in sh.get_parts(geom)
        if isinstance(p, (sh.Polygon, sh.MultiPolygon)) and not p.is_empty
    ]
    return sh.union_all(parts) if parts else sh.Polygon()


def _resistance_squares(island, start, end, pitch, window):
    """Area/length-conserving hybrid mimetic cut-cell sheet solver on *window*."""
    if window is None:
        return dict(pitch_mm=pitch, reason="contact extent outside resource limits")
    x0, y0, x1, y1 = window
    nx = math.ceil((x1 - x0) / pitch - 1.0e-9)
    ny = math.ceil((y1 - y0) / pitch - 1.0e-9)
    if min(nx, ny) < 1 or nx * ny > _MAX_CELLS:
        return dict(pitch_mm=pitch, reason="mesh extent outside resource limits")
    win_box = sh.box(x0, y0, x1, y1)
    clipped = _extract_poly(sh.make_valid(island).intersection(win_box))
    if clipped.is_empty or clipped.area <= 0.0:
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")
    start_cu = _extract_poly(clipped.intersection(sh.make_valid(start)))
    end_cu = _extract_poly(clipped.intersection(sh.make_valid(end)))
    if start_cu.is_empty or end_cu.is_empty:
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")
    if start_cu.intersection(end_cu).area > 1.0e-12 * pitch * pitch:
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")

    xs = x0 + pitch * (np.arange(nx, dtype=np.float64) + 0.5)
    ys = y0 + pitch * (np.arange(ny, dtype=np.float64) + 0.5)
    cut = discretize_layer_cut_cells(clipped, xs, ys, pitch, pitch)
    n_full = cut.n_full
    n_pieces = cut.n_pieces
    total_nodes = n_full + n_pieces
    if total_nodes == 0:
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")

    poly_parts = []
    area_parts = []
    if n_full > 0:
        fr, fc = np.nonzero(cut.full)
        half = 0.5 * pitch
        full_boxes = sh.box(xs[fc] - half, ys[fr] - half, xs[fc] + half, ys[fr] + half)
        poly_parts.append(full_boxes)
        area_parts.append(np.full(n_full, pitch * pitch, dtype=np.float64))
    if n_pieces > 0:
        poly_parts.append(np.asarray(cut.piece_polygons, dtype=object))
        area_parts.append(np.asarray(cut.piece_areas_mm2, dtype=np.float64))
    all_polys = np.concatenate(poly_parts) if len(poly_parts) > 1 else poly_parts[0]
    all_areas = np.concatenate(area_parts) if len(area_parts) > 1 else area_parts[0]

    ov_start = sh.area(sh.intersection(all_polys, start_cu))
    ov_end = sh.area(sh.intersection(all_polys, end_cu))
    source = ov_start >= 0.5 * all_areas - 1.0e-12
    if not np.any(source):
        source = ov_start > 1.0e-6 * all_areas
    sink = ov_end >= 0.5 * all_areas - 1.0e-12
    if not np.any(sink):
        sink = ov_end > 1.0e-6 * all_areas
    if not np.any(source) or not np.any(sink) or np.any(source & sink):
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")

    conn_u = np.concatenate((cut.reg_u, cut.open_u))
    conn_v = np.concatenate((cut.reg_v, cut.open_v))
    adj_conn = sparse.coo_matrix(
        (
            np.ones(2 * len(conn_u), dtype=np.int8),
            (np.concatenate((conn_u, conn_v)), np.concatenate((conn_v, conn_u))),
        ),
        shape=(total_nodes, total_nodes),
    ).tocsr()
    _, labels = sparse.csgraph.connected_components(adj_conn, directed=False)
    common = np.intersect1d(labels[source], labels[sink])
    if not common.size:
        return dict(pitch_mm=pitch, reason="contacts overlap or no connected grid")

    occupied = np.isin(labels, common)
    count = int(occupied.sum())
    remap = np.full(total_nodes, -1, dtype=np.int64)
    remap[occupied] = np.arange(count, dtype=np.int64)

    u_raw = np.concatenate((cut.reg_u, cut.cut_u))
    v_raw = np.concatenate((cut.reg_v, cut.cut_v))
    w_raw = np.concatenate((np.ones(len(cut.reg_u), dtype=np.float64), cut.cut_w))
    edge_keep = occupied[u_raw] & occupied[v_raw]
    eu = remap[u_raw[edge_keep]]
    ev = remap[v_raw[edge_keep]]
    ew = w_raw[edge_keep]

    off_r = np.concatenate((eu, ev))
    off_c = np.concatenate((ev, eu))
    off_v = np.concatenate((-ew, -ew))
    diag = np.zeros(count, dtype=np.float64)
    np.add.at(diag, eu, ew)
    np.add.at(diag, ev, ew)
    idx_d = np.arange(count, dtype=np.int64)
    lap = sparse.coo_matrix(
        (
            np.concatenate((off_v, diag)),
            (np.concatenate((off_r, idx_d)), np.concatenate((off_c, idx_d))),
        ),
        shape=(count, count),
    ).tocsr()

    src_occ = source[occupied]
    snk_occ = sink[occupied]
    u = src_occ.astype(np.float64)
    free = ~(src_occ | snk_occ)
    if free.any():
        u[free] = spsolve(lap[free][:, free].tocsc(), -(lap @ u)[free])
    flux = lap @ u
    inflow = float(flux[src_occ].sum())
    residual = float(np.abs(flux[free]).sum()) if free.any() else 0.0
    if not (math.isfinite(inflow) and inflow > 0 and residual < 1e-5 * inflow):
        return dict(pitch_mm=pitch, reason="DC solve did not conserve current")
    return dict(
        pitch_mm=pitch,
        cells=count,
        squares=round(1.0 / inflow, 9),
        source_cells=int(src_occ.sum()),
        sink_cells=int(snk_occ.sum()),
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
    worst = meshes[-1]["one_sink_rise_c"]
    result.update(
        one_sink_margin_c=round(rise_c - worst, 6),
        equal_pad_margin_c=round(rise_c - worst / 4, 6),
        status="review" if worst / 4 < rise_c else "blocked",
        required_boundary="one_fixed_pad" if worst < rise_c else "both_pads_fixed",
    )
    return result
