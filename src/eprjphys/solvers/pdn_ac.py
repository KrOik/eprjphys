"""Two-stage differential PDN sweep. Only the reduced port system is dense."""

from __future__ import annotations

import math
import re
from collections import OrderedDict
from contextlib import nullcontext
from threading import RLock

import numpy as np
import shapely
from scipy.sparse import bmat, coo_matrix, csc_matrix, csr_matrix, diags, vstack
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

from eprjphys.core.capacitor_derating import is_non_mlcc_dielectric, resolve_capacitor_derating
from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.passive_fields import capacitor_fields
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.power_components import supply_contacts
from eprjphys.core.spice_passive import parse_spice
from eprjphys.core.touchstone import parse_touchstone
from eprjphys.core.units import CU_SIGMA_20C, NOMINAL_1OZ_COPPER_M

from .dc_contacts import effective_radius_mm
from .gnd_decap_helpers import (
    dielectric_between_layers,
    layer_effective_return_heights_m,
)
from .gnd_return import (
    parse_capacitance_farads,
    sheet_impedance_ohm_per_sq,
    skin_depth_m,
    via_partial_inductance_h,
)
from .mesh_25d import (
    BoardDiscretization,
    NodeSet,
)
from .mesh_geometry import terminal_geometry
from .parallel_pool import ParallelSweepExecutor, sweep_threads
from .pdn_network import _contact
from .pdn_transient import step_response
from .power_tree import diode_for, terminals
from .return_planes import SheetCoupling

_MU0 = 1.25663706212e-6
_EPS0 = 8.8541878128e-12
_CAP_REF_RE = re.compile(r"^C\d+[A-Z]?$", re.I)
_NON_CAP_C_REF_RE = re.compile(
    r"^(?:CN|CON|CONN|CARD|CH|CLK|COM|CPU|CRYS|CAP)\d*$", re.I
)
_NON_CAP_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:CONN|HDR|HEADER|WAFER|AUDIO|JACK|USB|RJ45|TF-|FPC|FFC|"
    r"R0201|R0402|R0603|R0805|R1206|R2512|RES|IND|SOD|SOT|QFN|QFP|SOIC|SOP|DIP)(?:$|[\s_./\d-])",
    re.I,
)
_CACHE_LOCK = RLock()
_AC_GRID_CACHE: OrderedDict[tuple[int, float], tuple[object, BoardDiscretization]] = OrderedDict()
_RAIL_CU_CACHE: OrderedDict[tuple, tuple[object, object, dict[str, int], int, np.ndarray, dict]] = (
    OrderedDict()
)


def _is_capacitor_component(ref: str, comp) -> bool:
    """Return True for standard `C1` and named capacitors (`CL1`, `CR2`, `CE1`), excluding connectors/resistors."""
    if comp is None or comp.dnp or _NON_CAP_C_REF_RE.match(ref):
        return False
    if _CAP_REF_RE.match(ref):
        return True
    if not ref.upper().startswith("C"):
        return False
    fp_txt = (comp.footprint_name or comp.footprint or "").strip()
    if fp_txt and _NON_CAP_FP_RE.search(fp_txt):
        return False
    return capacitor_fields(comp).nominal is not None


def _get_ac_discretization(
    board, dc_grid: BoardDiscretization, dx_mm: float
) -> BoardDiscretization:
    key = (id(dc_grid), dx_mm)
    with _CACHE_LOCK:
        hit = _AC_GRID_CACHE.get(key)
        if hit is not None and hit[0] is dc_grid:
            try:
                hit[1].check_board(board)
                _AC_GRID_CACHE.move_to_end(key)
                return hit[1]
            except ValueError:
                _AC_GRID_CACHE.pop(key, None)
        # Coarsening changes the pitch, not the representation of narrow copper paths.
        ac_grid = BoardDiscretization(
            board,
            dx_mm=dx_mm,
            max_grid_cells=dc_grid.max_grid_cells,
            use_cut_cells=dc_grid.use_cut_cells,
        )
        _AC_GRID_CACHE[key] = (dc_grid, ac_grid)
        while len(_AC_GRID_CACHE) > 4:
            _AC_GRID_CACHE.popitem(last=False)
    return ac_grid


def smith_target(total_mv, delta_mv, accuracy_mv, step_a, slew_a_per_us):
    low, high = total_mv if isinstance(total_mv, (list, tuple)) else (total_mv, total_mv)
    room = min(low + delta_mv, high - delta_mv) - accuracy_mv
    return room * 0.001 / abs(step_a), slew_a_per_us * 1e6 / (np.pi * abs(step_a))


def cavity_frequency_hz(length_m, width_m, er, m=1, n=0):
    return 299792458 / (2 * np.sqrt(er)) * np.hypot(m / length_m, n / width_m)


def mask_verdict(f, z, points, bandwidth_hz, upper_hz=None):
    x, y = np.array(points, float).T
    if np.any(np.diff(x) <= 0) or min(x) <= 0 or min(y) <= 0:
        raise ValueError("Mask needs increasing frequencies and positive impedances")
    mask = np.exp(np.interp(np.log(f), np.log(x), np.log(y)))
    active = (f >= bandwidth_hz) & (f <= (upper_hz or f[-1]))
    out = dict(mask_ohm=mask.tolist(), status="INCOMPLETE")
    if active.any():
        db = 20 * np.log10(mask / np.maximum(abs(z), 1e-18))
        i = np.argmin(np.where(active, db, np.inf))
        out.update(
            margin_db=db[i],
            worst_hz=f[i],
            peak_hz=f[np.argmax(abs(z) * active)],
            status="PASS" if db[i] >= 0 else "FAIL",
        )
    return out


def _edge_sites(xyz, u, v):
    """Per-edge endpoint coordinates for SheetCoupling.

    Two disconnected copper pieces of one cut cell can each own a face at the same lattice
    site on the same layer. They are side by side, not stacked, so give the duplicates a
    private row and let only genuinely stacked faces form inductive groups.
    """
    n = len(u)
    coords = np.vstack((xyz[u], xyz[v])).astype(np.int64)
    if n:
        a, b = coords[:n], coords[n:]
        key = np.column_stack((a, b[:, 2] == a[:, 2]))
        _, first = np.unique(key, axis=0, return_index=True)
        dup = np.ones(n, dtype=bool)
        dup[first] = False
        if dup.any():
            fake = int(coords[:, 1].max()) + 2 + 2 * np.arange(int(dup.sum()))
            coords[np.flatnonzero(dup), 1] = fake
            coords[n + np.flatnonzero(dup), 1] = fake + (b[dup, 1] - a[dup, 1])
    return coords, np.arange(n), n + np.arange(n)


def _node_voltage(field):
    return field.node_voltage_v if field.node_voltage_v is not None else field.voltage_v


def _via_skin_multiplier(plating_arr: np.ndarray, f: float, temp: float) -> np.ndarray:
    if f <= 0.0 or not len(plating_arr):
        return np.ones_like(plating_arr)
    delta = skin_depth_m(f, temp_c=temp)
    u = plating_arr / max(delta, 1.0e-12)
    mult = np.ones_like(u)
    hi = u > 25.0
    mid = (u >= 1.0e-3) & ~hi
    mult[hi] = u[hi]
    if np.any(mid):
        gt = u[mid] * (1.0 + 1.0j)
        mult[mid] = np.real(gt / np.tanh(gt))
    return mult


def _target_pad_self_radius_mm(region) -> float | None:
    if isinstance(region, NodeSet):
        return None
    geom = None if isinstance(region, np.ndarray) else terminal_geometry(region)
    if geom is not None and not geom.is_empty and geom.area > 1.0e-9:
        # Uniform-current self-radius of a filled 2D pad of area A (exact to <0.5% for squares/disks).
        return max(0.02, math.sqrt(float(geom.area) / math.pi) * math.exp(-0.25) * 1.0210)
    # Point terminal regularization floor (0.3 mm drill equivalent radius = 0.15 mm).
    return 0.15


def _via_sheet_radius_mm(mesh, rc, x_mm, y_mm, radius_mm):
    """Project a circular via land onto the sheet for the spreading correction.

    A cut-cell stencil includes cells touched only by the rim. Counting each
    as a full cell makes the effective radius jump as the grid pitch changes.
    This projection does not change which nodes the barrel connects.
    """
    dx, dy = mesh.dx_mm, mesh.dy_mm
    if not mesh.has_cut_cells or len(rc) == 1:
        return effective_radius_mm(rc, dx, dy)
    x = mesh.x_coords_mm[rc[:, 1]] - x_mm
    y = mesh.y_coords_mm[rc[:, 0]] - y_mm
    boxes = shapely.box(x - dx / 2, y - dy / 2, x + dx / 2, y + dy / 2)
    land = shapely.Point(0, 0).buffer(radius_mm, quad_segs=16)
    areas = shapely.area(shapely.intersection(boxes, land))
    if not areas.sum():
        return effective_radius_mm(rc, dx, dy)
    # Remove coordinate roundoff so translated copies share the radius cache.
    weights = np.round(areas / areas.sum(), 12)
    return effective_radius_mm(rc, dx, dy, weights / weights.sum())


def _has_surrounding_plane(mesh, layer_idx: int, x_mm: float, y_mm: float, inner_r_mm: float) -> bool:
    """True if *layer_idx* has continuous plane copper in the annulus outside a via antipad."""
    outer_r = max(inner_r_mm + 1.2 * max(mesh.dx_mm, mesh.dy_mm), inner_r_mm + 0.6)
    rr = np.flatnonzero(np.abs(mesh.y_coords_mm - y_mm) <= outer_r)
    cc = np.flatnonzero(np.abs(mesh.x_coords_mm - x_mm) <= outer_r)
    if len(rr) < 2 or len(cc) < 2:
        return False
    dist = np.hypot(mesh.y_coords_mm[rr, None] - y_mm, mesh.x_coords_mm[None, cc] - x_mm)
    ring = (dist >= inner_r_mm) & (dist <= outer_r)
    if int(np.count_nonzero(ring)) < 4:
        return False
    sub = mesh.copper_mask[layer_idx][np.ix_(rr, cc)]
    return float(np.mean(sub[ring])) >= 0.75
def _is_intact_2d_sheet(mesh, layer_idx: int, rc: np.ndarray) -> bool:
    """True only when the stencil sits inside a continuous 2D copper sheet (not an isolated SMD pad/trace)."""
    ny, nx = mesh.copper_mask.shape[1:]
    r_min, c_min = int(rc[:, 0].min()) - 1, int(rc[:, 1].min()) - 1
    r_max, c_max = int(rc[:, 0].max()) + 1, int(rc[:, 1].max()) + 1
    if r_min < 0 or c_min < 0 or r_max >= ny or c_max >= nx:
        return False
    sub_mask = mesh.copper_mask[layer_idx, r_min : r_max + 1, c_min : c_max + 1]
    if not bool(np.all(sub_mask)):
        return False
    if mesh.cut_cells:
        cut_map = mesh.cut_cells if isinstance(mesh.cut_cells, dict) else getattr(mesh.cut_cells, "cells", {})
        for rr in range(r_min, r_max + 1):
            for cc in range(c_min, c_max + 1):
                if (layer_idx, rr, cc) in cut_map:
                    return False
    return True


def _expand_small_stencil_on_plane(
    mesh, layer_idx: int, region, cells: np.ndarray, weights: np.ndarray, r_target: float
):
    """Distribute a point/sub-cell contact over an intact disk of radius >= r_target so r_eff >= r_target."""
    geom = None if isinstance(region, np.ndarray) else terminal_geometry(region)
    if geom is not None and not geom.is_empty:
        c_pt = geom.centroid
        cx, cy = float(c_pt.x), float(c_pt.y)
    else:
        rc0 = mesh.copper_coords[cells, 1:]
        cx = float(weights @ mesh.x_coords_mm[rc0[:, 1]])
        cy = float(weights @ mesh.y_coords_mm[rc0[:, 0]])
    h = max(float(mesh.dx_mm), float(mesh.dy_mm))
    reach = r_target / 0.75 + 0.5 * h
    rr = np.flatnonzero(np.abs(mesh.y_coords_mm - cy) <= reach + 1.0e-9)
    cc = np.flatnonzero(np.abs(mesh.x_coords_mm - cx) <= reach + 1.0e-9)
    if not len(rr) or not len(cc) or len(rr) * len(cc) > 2048:
        return cells, weights
    sub = mesh.copper_mask[layer_idx][np.ix_(rr, cc)]
    if not bool(np.all(sub)):
        return cells, weights
    dist = np.hypot(mesh.y_coords_mm[rr, None] - cy, mesh.x_coords_mm[None, cc] - cx)
    sel = dist <= reach + 1.0e-9
    if not np.any(sel):
        return cells, weights
    cand_ids = mesh.cell_id[layer_idx][np.ix_(rr, cc)][sel]
    if np.any(cand_ids < 0) or len(np.unique(mesh.labels[cand_ids])) != 1:
        return cells, weights
    if mesh.labels[cand_ids[0]] != mesh.labels[cells[0]]:
        return cells, weights
    w_new = np.full(len(cand_ids), 1.0 / len(cand_ids), dtype=float)
    return cand_ids.astype(np.int64), w_new


def _build_ac_assembly_pattern(
    n_free: int,
    uf: np.ndarray,
    vf: np.ndarray,
    coupling_i: np.ndarray,
    coupling_j: np.ndarray,
    base_total: csc_matrix | None,
) -> tuple[csr_matrix, np.ndarray, np.ndarray, np.ndarray | None]:
    """Precompute canonical CSC sparsity + linear gather map for AC nodal admittance.

    Maps the concatenated weight vector ``w = [y, y_via, y_cap, mutual]`` directly to
    ``csc.data`` in one compiled CSR SpMV (``gather @ w + base_data``), avoiding
    per-frequency ``diags + coo_matrix`` and triple sparse ``diff.T @ C @ diff`` products.
    """
    n_2node = len(uf)
    n_mut = len(coupling_i)
    n_w = n_2node + n_mut
    r_parts: list[np.ndarray] = []
    c_parts: list[np.ndarray] = []
    w_parts: list[np.ndarray] = []
    s_parts: list[np.ndarray] = []

    e_idx = np.arange(n_2node, dtype=np.int64)
    u_ok = uf >= 0
    v_ok = vf >= 0
    both = u_ok & v_ok
    if np.any(u_ok):
        r_parts.append(uf[u_ok])
        c_parts.append(uf[u_ok])
        w_parts.append(e_idx[u_ok])
        s_parts.append(np.ones(int(u_ok.sum()), dtype=np.float64))
    if np.any(v_ok):
        r_parts.append(vf[v_ok])
        c_parts.append(vf[v_ok])
        w_parts.append(e_idx[v_ok])
        s_parts.append(np.ones(int(v_ok.sum()), dtype=np.float64))
    if np.any(both):
        bu, bv, be = uf[both], vf[both], e_idx[both]
        n_b = len(bu)
        r_parts.extend((bu, bv))
        c_parts.extend((bv, bu))
        w_parts.extend((be, be))
        s_parts.extend((-np.ones(n_b, dtype=np.float64), -np.ones(n_b, dtype=np.float64)))

    if n_mut:
        ui, vi = uf[coupling_i], vf[coupling_i]
        uk, vk = uf[coupling_j], vf[coupling_j]
        m_w = n_2node + np.arange(n_mut, dtype=np.int64)
        for p, q, sign in ((ui, uk, 1.0), (vi, vk, 1.0), (ui, vk, -1.0), (vi, uk, -1.0)):
            ok = (p >= 0) & (q >= 0)
            if np.any(ok):
                pp, qq, ww = p[ok], q[ok], m_w[ok]
                sv = np.full(len(pp), sign, dtype=np.float64)
                r_parts.extend((pp, qq))
                c_parts.extend((qq, pp))
                w_parts.extend((ww, ww))
                s_parts.extend((sv, sv))

    rows = np.concatenate(r_parts) if r_parts else np.empty(0, dtype=np.int64)
    cols = np.concatenate(c_parts) if c_parts else np.empty(0, dtype=np.int64)
    wcols = np.concatenate(w_parts) if w_parts else np.empty(0, dtype=np.int64)
    signs = np.concatenate(s_parts) if s_parts else np.empty(0, dtype=np.float64)

    tmpl_r = rows
    tmpl_c = cols
    base_coo = base_total.tocoo() if base_total is not None and base_total.nnz else None
    if base_coo is not None:
        tmpl_r = np.r_[tmpl_r, base_coo.row.astype(np.int64)]
        tmpl_c = np.r_[tmpl_c, base_coo.col.astype(np.int64)]

    template = csc_matrix(
        (np.ones(len(tmpl_r), dtype=np.int8), (tmpl_r, tmpl_c)),
        shape=(n_free, n_free),
    )
    template.sum_duplicates()
    template.sort_indices()
    indptr = template.indptr
    indices = template.indices
    nnz = int(len(indices))

    csc_cols = np.repeat(np.arange(n_free, dtype=np.int64), np.diff(indptr))
    csc_keys = csc_cols * n_free + indices.astype(np.int64)
    slots = np.searchsorted(csc_keys, cols * n_free + rows) if len(rows) else np.empty(0, dtype=np.int64)
    gather = csr_matrix((signs, (slots, wcols)), shape=(nnz, n_w))
    gather.sum_duplicates()

    base_data: np.ndarray | None = None
    if base_coo is not None:
        base_data = np.zeros(nnz, dtype=np.complex128)
        b_slots = np.searchsorted(
            csc_keys,
            base_coo.col.astype(np.int64) * n_free + base_coo.row.astype(np.int64),
        )
        np.add.at(base_data, b_slots, base_coo.data)

    return gather, indices, indptr, base_data


def _stamp_port_branches(inc, base, diff_aux):
    """Keep distributed contacts sparse using one current unknown per branch.

    Eliminating the current in [[A, D.T], [D, -Z]] gives A + D.T @ inv(Z) @ D.
    Forming that product explicitly makes a k-cell pad a k-by-k dense clique.
    The contact impedances come first and are overwritten at each anchor.
    """
    n = inc.shape[0]
    branches = []
    impedances = []
    if diff_aux is not None:
        branches.append(diff_aux)
        impedances.extend([1.0] * diff_aux.shape[0])
    fixed = None
    for j in np.flatnonzero(base):
        ids = np.flatnonzero(inc[:, j])
        vals = inc[ids, j]
        # Small source stencils are cheaper as a constant nodal stamp.
        if len(ids) > 32:
            branches.append(csr_matrix(inc[:, j][None, :]))
            impedances.append(1.0 / base[j])
        else:
            stamp = coo_matrix(
                (
                    base[j] * np.outer(vals, vals).ravel(),
                    (np.repeat(ids, len(ids)), np.tile(ids, len(ids))),
                ),
                shape=(n, n),
            ).tocsc()
            fixed = stamp if fixed is None else fixed + stamp
    if not branches:
        return inc, fixed
    d = vstack(branches, format="csr")
    fixed = bmat([[fixed, d.T], [d, -diags(impedances)]], format="csc")
    return np.pad(inc, ((0, d.shape[0]), (0, 0))), fixed


def _solve_anchor(model, f: float) -> np.ndarray:
    """One sparse factorization and a block triangular solve for *all* ports."""
    (
        thicknesses,
        temp,
        geom,
        level,
        h_eff,
        coupling,
        via_r_arr,
        via_l_arr,
        via_p_arr,
        caps_arr,
        cap_td_arr,
        contact_layers,
        contact_squares,
        gather,
        csc_indices,
        csc_indptr,
        base_data,
        contact_slots,
        inc,
        panel_size,
    ) = model
    w = 2.0 * np.pi * f
    internal = np.array(
        [sheet_impedance_ohm_per_sq(f, t, 0, temp_c=temp) for t in thicknesses]
    )
    y = geom / (internal[level] + 1j * w * _MU0 * h_eff[level])
    mutual = coupling.admittance(w, internal, level, y)
    via_mult = _via_skin_multiplier(via_p_arr, f, temp)
    y_via = 1.0 / (via_r_arr * via_mult + 1j * w * via_l_arr) if len(via_r_arr) else np.empty(0, dtype=complex)
    y_cap = w * caps_arr * (cap_td_arr + 1j) if len(caps_arr) else np.empty(0, dtype=complex)
    weights = np.r_[y, y_via, y_cap, mutual]
    data = gather @ weights
    if base_data is not None:
        data = data + base_data
    if len(contact_slots):
        z_sheet = internal[contact_layers] + 1j * w * _MU0 * h_eff[contact_layers]
        z_contact = contact_squares * z_sheet
        data[contact_slots] = -np.where(np.abs(z_contact) > 1.0e-15, z_contact, 1.0e-12)
    n_free = inc.shape[0]
    matrix = csc_matrix((data, csc_indices, csc_indptr), shape=(n_free, n_free), copy=False)
    matrix.has_canonical_format = True
    try:
        lu = splu(
            matrix,
            permc_spec="MMD_AT_PLUS_A",
            diag_pivot_thresh=0.001,
            options={"SymmetricMode": True},
        )
    except RuntimeError:
        lu = splu(matrix)
    # Incidence columns touch only port cells. Keep them sparse in the worker
    # snapshot and materialize a bounded block per solve, sharing the same LU.
    response = np.empty((inc.shape[1], inc.shape[1]), dtype=complex)
    for start in range(0, inc.shape[1], panel_size):
        panel = slice(start, start + panel_size)
        rhs = inc[:, panel].toarray(order="F")
        response[:, panel] = inc.T @ lu.solve(rhs)
    return response


def _solve_anchor_band(model, band):
    return [_solve_anchor(model, f) for f in band]


def _copper(grid, board, nets, ground, ports, anchors, base, near_rail, temp, *, full_prefix=0):
    meshes = {net: grid.copper(net) for net in nets}
    m_first = next(iter(meshes.values()))
    z_map = dict(zip(m_first.layer_names, m_first.layer_z_mm, strict=False))
    n_cu = len(m_first.layer_names)
    gaps = np.empty(max(0, n_cu - 1), dtype=float)
    gap_ers = np.empty(max(0, n_cu - 1), dtype=float)
    gap_tds = np.empty(max(0, n_cu - 1), dtype=float)
    for i in range(n_cu - 1):
        h_m, eff_er, eff_td = dielectric_between_layers(
            board, m_first.layer_names[i], m_first.layer_names[i + 1], z_map
        )
        gaps[i] = h_m
        gap_ers[i] = eff_er
        gap_tds[i] = eff_td

    coords = []
    edges = []
    widths = []
    vertical = []
    via_r = []
    via_l = []
    via_p = []
    offset = {}
    labels = {}
    total = 0
    m_any = None
    for net, m in meshes.items():
        m_any = m
        offset[net] = total
        total += len(m.copper_coords)
        coords.append(m.copper_coords)
        u, v = np.r_[m.u_x, m.u_y], np.r_[m.v_x, m.v_y]
        edges.append(np.array([u, v]) + offset[net])
        widths.append(np.r_[m.geom_x, m.geom_y] / m.thicknesses_m[m.copper_coords[u, 0]])
        vertical.append(np.array([m.u_via, m.v_via]) + offset[net])
        via_r_net = 1.0 / m.conductances(np.full_like(m.copper_mask, temp, dtype=float))[3]

        z_mm_arr = np.asarray(m.layer_z_mm, dtype=float)
        if len(m.u_via):
            hu_net = m.copper_coords[m.u_via, 0]
            hv_net = m.copper_coords[m.v_via, 0]
            via_l_net = 2.0e-10 * np.abs(z_mm_arr[hu_net] - z_mm_arr[hv_net])
            via_p_net = np.full(len(m.u_via), 20.0e-6, dtype=float)
            for meta in m.via_meta:
                plating_m = max(
                    float(getattr(meta.via, "plating_m", None) or 20.0e-6),
                    1.0e-6,
                )
                drill_mm = max(float(meta.via.drill_mm), 0.05)
                pad_mm = max(float(getattr(meta.via, "pad_mm", drill_mm) or drill_mm), drill_mm)
                r_drill_mm = 0.5 * drill_mm
                antipad_r_mm = 0.5 * pad_mm + 0.25
                vx_mm, vy_mm = float(meta.via.x_mm), float(meta.via.y_mm)
                for seg in meta.segments:
                    k_cells = max(1, len(seg.u_cells))
                    lo_ly, hi_ly = min(seg.l_a, seg.l_b), max(seg.l_a, seg.l_b)
                    if not len(gaps) or hi_ly <= lo_ly:
                        l_seg_eff = via_partial_inductance_h(drill_mm, seg.seg_len_m)
                        delta_r = 0.0
                    else:
                        l_seg_eff = 0.0
                        delta_r = 0.0
                        rc_lo = m.copper_coords[seg.u_cells if seg.l_a == lo_ly else seg.v_cells, 1:]
                        rc_hi = m.copper_coords[seg.v_cells if seg.l_b == hi_ly else seg.u_cells, 1:]
                        for g_idx in range(lo_ly, hi_ly):
                            h_g = gaps[g_idx]
                            in_cavity = False
                            r_eff_cav = None
                            for own_ly, own_rc, opp_ly in (
                                (g_idx, rc_lo if g_idx == lo_ly else None, g_idx + 1),
                                (g_idx + 1, rc_hi if g_idx + 1 == hi_ly else None, g_idx),
                            ):
                                own_intact = (
                                    own_rc is not None
                                    and _is_intact_2d_sheet(m, own_ly, own_rc)
                                ) or _has_surrounding_plane(m, own_ly, vx_mm, vy_mm, antipad_r_mm)
                                if not own_intact:
                                    continue
                                opp_intact = any(
                                    opp_net != net
                                    and _has_surrounding_plane(
                                        opp_m, opp_ly, vx_mm, vy_mm, antipad_r_mm
                                    )
                                    for opp_net, opp_m in meshes.items()
                                )
                                if opp_intact:
                                    in_cavity = True
                                    if own_rc is not None:
                                        r_eff_cav = _via_sheet_radius_mm(
                                            m, own_rc, vx_mm, vy_mm, 0.5 * pad_mm
                                        )
                                    else:
                                        r_eff_cav = antipad_r_mm
                                    if own_rc is not None and r_eff_cav > r_drill_mm:
                                        sq_r = math.log(r_eff_cav / r_drill_mm) / (2.0 * math.pi)
                                        r_sq = sheet_impedance_ohm_per_sq(
                                            0.0, float(m.thicknesses_m[own_ly]), 0, temp_c=temp
                                        ).real
                                        delta_r += sq_r * r_sq
                                    break
                            if in_cavity and r_eff_cav is not None:
                                # Sub-cell coaxial core complement to the 2.5D SheetCoupling cavity mesh:
                                # L_mesh(d/r_eff) + L_sub(r_eff/r_drill) = mu0*h/(2*pi) * ln(d/r_drill).
                                sq_cav = math.log(max(r_eff_cav, 0.35 * r_drill_mm) / r_drill_mm) / (
                                    2.0 * math.pi
                                )
                                l_gap = max(2.0e-12, sq_cav * (_MU0 * h_g) + _MU0 * h_g / (8.0 * math.pi))
                            else:
                                l_gap = via_partial_inductance_h(drill_mm, h_g)
                            l_seg_eff += l_gap
                    via_l_net[seg.edge_start : seg.edge_end] = k_cells * max(2.0e-12, l_seg_eff)
                    via_p_net[seg.edge_start : seg.edge_end] = plating_m
                    if delta_r > 0.0:
                        via_r_net[seg.edge_start : seg.edge_end] += k_cells * delta_r
            via_l.extend(via_l_net)
            via_p.extend(via_p_net)
        via_r.extend(via_r_net)

    m = m_any
    xyz = np.vstack(coords)
    u, v = np.hstack(edges)
    a, b = np.hstack(vertical)
    geom = np.concatenate(widths)

    cu_stack = board.copper_layers()
    if len(cu_stack) == n_cu:
        heights_map = layer_effective_return_heights_m(board, cu_stack, z_map)
        h_eff = np.array(
            [heights_map.get(name, max(float(gaps.sum()) * 0.5, 1.0e-4)) for name in m.layer_names],
            dtype=float,
        )
    else:
        fallback_h = max(float(gaps.sum()) * 0.5, 1.0e-4)
        h_eff = np.full(n_cu, fallback_h, dtype=float)

    coupling = SheetCoupling.build(*_edge_sites(xyz, u, v), geom, gaps)
    level = xyz[u, 0]
    # Each incidence column is a differential (power, return) pad pair.
    if total * len(ports) > 20_000_000:
        raise ValueError("PDN port system too large. Increase dx_mm or reduce ports")

    # Build Peaceman contact projections/sub-cell spreading branches on intact 2D sheets.
    aux_contacts: list[tuple[int, float, np.ndarray, np.ndarray, int, float]] = []
    injection = np.zeros((total, len(ports)))
    for j, pair in enumerate(ports):
        for sign, p in zip((1, -1), pair, strict=True):
            if p is None:
                continue
            if p.net in labels and labels[p.net] != p.island:
                raise ValueError(f"DISCONNECTED AC port on {p.net}")
            labels[p.net] = p.island
            mp = meshes[p.net]
            entries = getattr(p, "entries", None)
            if not entries:
                np.add.at(injection[:, j], p.cells + offset[p.net], p.weights * sign)
                continue
            n_terms = float(len(entries))
            for term, layer_idx, _mask in entries:
                c_term, w_term = mp.resolve_terminal_nodes(layer_idx, term.region)
                sel = mp.labels[c_term] == p.island[1]
                if not np.any(sel):
                    continue
                c_term = c_term[sel]
                w_term = w_term[sel]
                w_sum = float(w_term.sum())
                if w_sum > 0:
                    w_term = w_term / w_sum
                r_target = _target_pad_self_radius_mm(term.region)
                rc = mp.copper_coords[c_term, 1:]
                if r_target is not None and _is_intact_2d_sheet(mp, layer_idx, rc):
                    r_eff = effective_radius_mm(rc, mp.dx_mm, mp.dy_mm, w_term)
                    if r_eff < r_target * (1.0 - 1.0e-6):
                        c_term, w_term = _expand_small_stencil_on_plane(
                            mp, layer_idx, term.region, c_term, w_term, r_target
                        )
                        rc = mp.copper_coords[c_term, 1:]
                        r_eff = effective_radius_mm(rc, mp.dx_mm, mp.dy_mm, w_term)
                    if r_eff > r_target * (1.0 + 1.0e-6):
                        squares = math.log(r_eff / r_target) / (2.0 * math.pi)
                        aux_contacts.append(
                            (
                                j,
                                sign / n_terms,
                                c_term + offset[p.net],
                                w_term,
                                int(layer_idx),
                                squares,
                            )
                        )
                        continue
                np.add.at(injection[:, j], c_term + offset[p.net], (w_term / n_terms) * sign)

    active = np.zeros(total, bool)
    for net, (_, island) in labels.items():
        active[offset[net] : offset[net] + len(meshes[net].labels)] = meshes[net].labels == island
    # Drop uncontacted islands. Aggregate only distant ground cells on the same layer.
    parent = np.arange(total)
    if ground in meshes and near_rail:
        ids = np.arange(offset[ground], offset[ground] + len(meshes[ground].labels))
        pinned = np.flatnonzero(np.any(injection, axis=1))
        if aux_contacts:
            pinned = np.unique(
                np.r_[pinned, np.concatenate([c_ids for _, _, c_ids, _, _, _ in aux_contacts])]
            )
        near = np.r_[np.arange(offset[ground]), pinned]
        distances = cKDTree(xyz[near, 1:]).query(xyz[ids, 1:])[0] * grid.dx_mm
        far = ids[(distances > max(5.0, gaps.sum() * 5000)) & active[ids]]
        if far.size:
            _, first, idx = np.unique(
                xyz[far] // [1, 3, 3], axis=0, return_index=True, return_inverse=True
            )
            parent[far] = far[first[idx.ravel()]]
    live, idx = np.unique(parent[active], return_inverse=True)
    # Only an actual contraction needs separate low-frequency solves. Skip
    # those anchors here: the caller supplies them from the full return mesh.
    prefix = full_prefix if len(live) < len(idx) else 0
    frequencies = anchors[prefix:]
    project = coo_matrix(
        (np.ones(len(idx)), (np.flatnonzero(active), idx)), shape=(total, len(live))
    ).tocsr()
    inc = project.T @ injection
    # Overlap capacitance + dielectric loss tangent between successive unlike sheets.
    cap_u = []
    cap_v = []
    caps = []
    cap_tds = []
    if ground in meshes and len(gaps):
        g = meshes[ground]
        cell_area_m2 = (g.dx_mm * 0.001) * (g.dy_mm * 0.001)
        for net, h in meshes.items():
            if net == ground:
                continue
            for i in range(len(gaps) + 1):
                for k in (i - 1, i + 1):
                    if not 0 <= k <= len(gaps):
                        continue
                    mask = g.copper_mask[i] & h.copper_mask[k]
                    n_ov = int(mask.sum())
                    if not n_ov:
                        continue
                    g_idx = min(i, k)
                    c_cell = _EPS0 * gap_ers[g_idx] * cell_area_m2 / gaps[g_idx]
                    td_cell = gap_tds[g_idx]
                    cap_u.extend(g.cell_id[i][mask] + offset[ground])
                    cap_v.extend(h.cell_id[k][mask] + offset[net])
                    caps.extend([c_cell] * n_ov)
                    cap_tds.extend([td_cell] * n_ov)
    src, dst = np.r_[u, a, cap_u].astype(int), np.r_[v, b, cap_v].astype(int)
    keep = active[src] & active[dst]
    live_of_global = np.full(total, -1, dtype=np.int64)
    live_of_global[active] = idx
    n_base_live = len(live)

    n_aux = len(aux_contacts)
    contact_layers = np.empty(n_aux, dtype=np.int64)
    contact_squares = np.empty(n_aux, dtype=float)
    diff_aux: csr_matrix | None = None
    if n_aux:
        inc_ext = np.zeros((n_base_live + n_aux, inc.shape[1]), dtype=float)
        inc_ext[:n_base_live] = inc
        c_rows, c_cols, c_vals = [], [], []
        for k_aux, (port_j, inj_val, c_ids, w_term, layer_idx, squares) in enumerate(aux_contacts):
            aux_col = n_base_live + k_aux
            inc_ext[aux_col, port_j] += inj_val
            contact_layers[k_aux] = layer_idx
            contact_squares[k_aux] = squares
            c_rows.append(k_aux)
            c_cols.append(aux_col)
            c_vals.append(1.0)
            # Apply the same projection to the sparse stencil directly.
            # COO -> CSR adds weights if several cells map to one live node.
            cols = live_of_global[c_ids]
            valid = cols >= 0
            c_rows.extend([k_aux] * int(valid.sum()))
            c_cols.extend(cols[valid].tolist())
            c_vals.extend((-w_term[valid]).tolist())
        diff_aux = coo_matrix(
            (c_vals, (c_rows, c_cols)),
            shape=(n_aux, n_base_live + n_aux),
        ).tocsr()
        inc = inc_ext

    free_map = np.arange(n_base_live, dtype=np.int64)
    if ground in meshes:
        # Fix gauge on an actual copper node (never an auxiliary contact node).
        cand_fixed = np.flatnonzero(inc[:n_base_live, 0] < 0)
        if not len(cand_fixed):
            g_slice = active[offset[ground] : offset[ground] + len(meshes[ground].labels)]
            g_global = offset[ground] + np.flatnonzero(g_slice)[0]
            cand_fixed = np.flatnonzero(project.getrow(g_global).toarray().ravel())
        fixed = int(cand_fixed[0])
        free = np.arange(inc.shape[0]) != fixed
        inc = inc[free]
        if diff_aux is not None:
            diff_aux = diff_aux[:, free].tocsr()
        free_map = np.full(n_base_live, -1, dtype=np.int64)
        free_map[:fixed] = np.arange(fixed, dtype=np.int64)
        free_map[fixed + 1 :] = np.arange(fixed, n_base_live - 1, dtype=np.int64)

    uf = np.where(keep, free_map[np.maximum(live_of_global[src], 0)], -1)
    vf = np.where(keep, free_map[np.maximum(live_of_global[dst], 0)], -1)
    same_end = uf == vf
    if np.any(same_end):
        uf = np.where(same_end, -1, uf)
        vf = np.where(same_end, -1, vf)

    n_voltage = len(inc)
    inc, base_total = _stamp_port_branches(inc, base, diff_aux)
    inc = csc_matrix(inc, dtype=complex)
    panel_size = max(1, min(inc.shape[1], (32 * 2**20) // (16 * inc.shape[0])))
    via_r_arr = np.asarray(via_r, dtype=float)
    via_l_arr = np.asarray(via_l, dtype=float)
    via_p_arr = np.asarray(via_p, dtype=float)
    caps_arr = np.asarray(caps, dtype=float)
    cap_td_arr = np.asarray(cap_tds, dtype=float)
    gather, csc_indices, csc_indptr, base_data = _build_ac_assembly_pattern(
        inc.shape[0], uf, vf, coupling.i, coupling.j, base_total
    )

    # In a sorted branch column the diagonal follows all voltage entries.
    contact_slots = csc_indptr[n_voltage + 1 : n_voltage + n_aux + 1] - 1
    model = (
        m.thicknesses_m,
        temp,
        geom,
        level,
        h_eff,
        coupling,
        via_r_arr,
        via_l_arr,
        via_p_arr,
        caps_arr,
        cap_td_arr,
        contact_layers,
        contact_squares,
        gather,
        csc_indices,
        csc_indptr,
        base_data,
        contact_slots,
        inc,
        panel_size,
    )
    # Coupled-layer separator fill can dominate even a single complex LU.
    # Reserve more per worker on deep stacks and retain the exact requested mesh.
    base_worker_mb = 192 if current_performance_budget() is not None else 64
    n = inc.shape[0]
    factor_bytes = n * max(8192, int(8 * n_cu * math.sqrt(n)))
    worker_mb = base_worker_mb + (factor_bytes + 48 * n * panel_size) // 2**20
    shared_mb = (16 * inc.nnz + 16 * gather.nnz) // 2**20
    executor = ParallelSweepExecutor(
        thread_threshold=500 * len(frequencies),
        worker_memory_mb=worker_mb,
        shared_memory_mb=shared_mb,
        max_blas_threads=1,
        uniform_cost=True,
    )
    if n > 120_000 and executor.available_mb < min(1024, worker_mb // 4):
        raise ValueError("PI AC memory pressure: insufficient RAM for a single factorization")
    work_size = n * len(frequencies)
    plan = executor.plan(len(frequencies), work_size)
    # The thread and process backends already limit BLAS. Low-memory
    # serial fallback must not launch a full BLAS team for each LU panel.
    with sweep_threads.limit() if plan.backend == "serial" else nullcontext():
        bands = executor.map_batches(_solve_anchor_band, model, frequencies, work_size=work_size)
    result = [z for band in bands for z in band]
    return np.array(result), dict(
        cells=int(active.sum()),
        unknowns=inc.shape[0],
        anchors=len(anchors),
        sweep_backend=plan.backend,
        sweep_workers=plan.workers,
        coarse_anchors=len(frequencies) if len(live) < len(idx) else 0,
    )


def _interpolate_copper_response(
    f: np.ndarray,
    anchors: np.ndarray,
    cu: np.ndarray,
    delta: np.ndarray,
    *,
    ports: slice = slice(None),
) -> np.ndarray:
    """Hybrid RL-impedance (LF) / Schur-admittance (HF cavity) interpolation.

    Below cavity resonance where ``Z_cu(f) ~ R(f) + j*w*L(f)`` has non-increasing
    skin-effect inductance, interpolating ``Re(Z)`` and ``Im(Z)/f`` preserves exact
    RL crossovers. Near and across parallel plane-cavity anti-resonances where ``Z_cu``
    has poles, ``Y_cu = Z_cu^{-1}`` varies smoothly (`G + j*w*C + 1/(R+j*w*L)`), so
    interpolating ``Y_cu`` and solving ``(Y_cu + diag(delta))^{-1}`` eliminates artificial
    pole spikes and captures physical Lorentzian cavity damping.
    """
    n_anchors, count, _ = cu.shape
    blas_guard = sweep_threads.limit() if count >= 16 else nullcontext()
    with blas_guard:
        y_cu = np.empty_like(cu)
        y_valid = np.zeros(n_anchors, dtype=bool)
        for k in range(n_anchors):
            try:
                if np.linalg.cond(cu[k]) < 1.0e11:
                    y_cu[k] = np.linalg.inv(cu[k])
                    y_valid[k] = True
            except np.linalg.LinAlgError:
                y_valid[k] = False

        # Interpolate each anchor interval in Y-space when approaching a cavity pole.
        use_y_interval = np.zeros(max(1, n_anchors - 1), dtype=bool)
        diag_idx = np.arange(count)
        for k in range(n_anchors - 1):
            if not (y_valid[k] and y_valid[k + 1]):
                continue
            im0 = cu[k, diag_idx, diag_idx].imag
            im1 = cu[k + 1, diag_idx, diag_idx].imag
            if np.any(im0 <= 0.0) or np.any(im1 <= 0.0):
                use_y_interval[k] = True
                continue
            l0 = im0 / anchors[k]
            l1 = im1 / anchors[k + 1]
            # Plane capacitance raises apparent L: Im(Z)/w = L0 / (1 - (w/w0)^2).
            # Skin effect below 5 MHz can shift narrow-port L even when Z stays smooth.
            # Switch to Y-space only above 5 MHz (or on a sign flip).
            if anchors[k + 1] >= 5.0e6 and np.any(l1 > 1.03 * np.maximum(l0, 1.0e-15)):
                use_y_interval[k] = True

        # Every port loads the system, but only the probe (or package balls)
        # needs an excitation and a returned response. Bound dense temporaries
        # independently of sweep length, including the 192-port case.
        selected = len(range(count)[ports])
        out = np.empty((len(f), selected, selected), dtype=np.complex128)
        interval_idx = np.clip(np.searchsorted(anchors, f, side="right") - 1, 0, n_anchors - 2)
        y_mask = use_y_interval[interval_idx]
        eye = np.eye(count, dtype=np.complex128)
        batch = max(1, 262_144 // (count * count))  # 4 MiB per complex matrix batch
        for use_y in (False, True):
            indices = np.flatnonzero(y_mask == use_y)
            for start in range(0, len(indices), batch):
                idx = indices[start : start + batch]
                iv = interval_idx[idx]
                freq = f[idx, None, None]
                f0 = anchors[iv, None, None]
                f1 = anchors[iv + 1, None, None]
                alpha = (freq - f0) / (f1 - f0)
                if use_y:
                    # For parallel RLC, f * Im(Y) is affine in f squared.
                    beta = (freq**2 - f0**2) / (f1**2 - f0**2)
                    y0, y1 = y_cu[iv], y_cu[iv + 1]
                    real = (1 - alpha) * y0.real + alpha * y1.real
                    imag = ((1 - beta) * (f0 * y0.imag) + beta * (f1 * y1.imag)) / freq
                    system = real + 1j * imag
                    system[:, diag_idx, diag_idx] += delta[idx]
                    rhs = np.broadcast_to(eye[:, ports], (len(idx), count, selected))
                else:
                    z0, z1 = cu[iv], cu[iv + 1]
                    real = (1 - alpha) * z0.real + alpha * z1.real
                    imag = freq * ((1 - alpha) * (z0.imag / f0) + alpha * (z1.imag / f1))
                    dense_z = real + 1j * imag
                    system = eye + dense_z * delta[idx, None, :]
                    rhs = dense_z[:, :, ports]
                out[idx] = np.linalg.solve(system, rhs)[:, ports, :]

    return out


def sweep(
    board, grid, load, reg, links, models, dc, fields, temperature, config, *, c_at_bias=None
):
    lo, hi = config.get("frequency_hz", [100, 1e9])
    density = config.get("points_per_decade", 200)
    if not 0 < lo < hi <= 1e12 or not 2 <= density <= 1000:
        raise ValueError("Invalid frequency sweep")
    if not 1 <= config.get("anchors_per_decade", 8) <= 24:
        raise ValueError("Choose 1..24 copper anchors per decade")
    decades = np.log10(hi / lo)
    f = np.geomspace(lo, hi, int(np.ceil(decades * density)) + 1)
    explicit_apd = "anchors_per_decade" in config
    apd = min(24, config.get("anchors_per_decade", 8))
    est_cells = len(grid.copper(load.net).copper_coords)
    if not dc["ideal_return"] and load.ground_net:
        est_cells += len(grid.copper(load.ground_net).copper_coords)
    if not explicit_apd:
        if est_cells > 15_000:
            apd = min(apd, 3)
        elif est_cells > 5_000:
            apd = min(apd, 4)
        # Below skin-effect onset (t / delta <= 0.17 => skin correction < 2e-5), bare
        # copper Z_cu(f) = R_dc + j*w*L_0 is linear in f; two endpoints capture it exactly
        # without spending 10+ full-return sparse factorizations in the flat LF band.
        t_max = max((ly.thickness_m for ly in board.copper_layers()), default=NOMINAL_1OZ_COPPER_M)
        f_skin_flat = min(
            1.0e5, 0.03 / (math.pi * _MU0 * CU_SIGMA_20C * max(t_max, 1.0e-6) ** 2)
        )
        if lo < f_skin_flat * 0.5 and hi > f_skin_flat:
            hi_dec = np.log10(hi / f_skin_flat)
            mid_anchors = np.geomspace(f_skin_flat, hi, max(2, int(np.ceil(hi_dec * apd)) + 1))
            anchors = np.r_[lo, mid_anchors]
        else:
            anchors = np.geomspace(lo, hi, int(np.ceil(decades * apd)) + 1)
        if hi > 3.0e7 and est_cells <= 25_000:
            bbox = board.bounding_box_mm()
            max_dim_m = (
                max(bbox[2] - bbox[0], bbox[3] - bbox[1]) * 1.0e-3 if bbox is not None else 0.15
            )
            er_max = max(
                (
                    float(ly.permittivity)
                    for ly in board.stackup
                    if ly.kind == "dielectric" and ly.permittivity
                ),
                default=4.5,
            )
            f_cav1 = 299_792_458.0 / (2.0 * max(max_dim_m, 1.0e-3) * math.sqrt(max(er_max, 1.0)))
            hf_lo = max(lo, 3.0e7, min(0.25 * f_cav1, 3.0e8))
            if hi > hf_lo * 1.05:
                hf_apd = 8 if est_cells > 5_000 else 12
                hf_dec = np.log10(hi / hf_lo)
                hf_anchors = np.geomspace(hf_lo, hi, max(2, int(np.ceil(hf_dec * hf_apd)) + 1))
                anchors = np.unique(np.r_[anchors, hf_anchors])
    else:
        anchors = np.geomspace(lo, hi, int(np.ceil(decades * apd)) + 1)
    s = 2j * np.pi * f
    gnd = load.ground_net
    ideal = dc["ideal_return"]
    contacts = supply_contacts(board) if config.get("infer_supply_pins") else {}

    def contact(net, ref, pins=(), *, use_grid=grid):
        if ideal and net == gnd:
            return None
        pins = pins or contacts.get((ref, net), ())
        return _contact(use_grid.copper(net), net, terminals(board, net, ref, pins))

    def pair(net, ref, pins=(), negative=(), *, use_grid=grid):
        return (
            contact(net, ref, pins, use_grid=use_grid),
            contact(gnd, ref, negative, use_grid=use_grid),
        )

    port_specs: list[tuple[tuple, tuple]] = []

    def add_port_pair(pos_spec, neg_spec):
        p_end = contact(*pos_spec) if pos_spec is not None else None
        q_end = contact(*neg_spec) if neg_spec is not None else None
        ports.append((p_end, q_end))
        port_specs.append((pos_spec, neg_spec))

    ports = []
    add_port_pair(
        (load.net, load.refdes, config.get("probe_pins", [])),
        None if ideal else (gnd, load.refdes, config.get("probe_ground_pins", [])),
    )
    base = [0]
    admittance = [np.zeros_like(s)]
    nets = list(dict.fromkeys([reg.output_net, load.net, *[x.output_net for x in links]]))
    for phase in reg.phases or [None]:
        ref = phase.refdes if phase else reg.refdes
        add_port_pair(
            (reg.output_net, ref, phase.pins if phase else []),
            None if ideal else (gnd, reg.refdes, ()),
        )
        base.append(100)
        admittance.append(
            1
            / (
                max(1e-7, config.get("vrm_r_ohm", 0.001) + (phase.resistance_ohm if phase else 0))
                + s * config.get("vrm_l_h", 1e-9)
            )
        )
    for link in links:
        add_port_pair(
            (link.input_net, link.refdes, ()),
            (link.output_net, link.refdes, ()),
        )
        base.append(100)
        z = link.resistance_ohm + s * link.esl_h
        if link.spice:
            z += parse_spice(models["spice"][link.spice]).impedance(f)
        if link.diode:
            z += diode_for(models, link.diode).impedance(f, dc["series"][link.refdes]["current_a"])
        admittance.append(1 / (z + 1e-10))
    active_islands: dict[str, tuple[str, int]] = {}
    for pair_item in ports:
        for port_end in pair_item:
            if port_end is not None and port_end.net not in active_islands:
                active_islands[port_end.net] = port_end.island
    capacitors = []
    values = {p.refdes: p for p in board.components}
    refs = board.net_to_refs()
    for net in nets:
        for ref in sorted(set(refs.get(net, [])) & set(refs.get(gnd, []))):
            spec = models.get("capacitors", {}).get(ref)
            comp = values.get(ref)
            if comp is not None and comp.dnp:
                continue
            if spec is None:
                if not _is_capacitor_component(ref, comp):
                    continue
                cap_f = capacitor_fields(comp)
                if cap_f.evidence == "dnp":
                    continue
                fp_txt = comp.footprint_name or comp.footprint
                c, inductance, r = parse_capacitance_farads(comp.value, fp_txt)
                if cap_f.nominal is not None and cap_f.nominal > 0:
                    c = float(cap_f.nominal)
                cap_m = cap_f.model()
                if cap_m is not None:
                    if cap_f.esl is not None or is_non_mlcc_dielectric(cap_m.get("dielectric")):
                        inductance = float(cap_m["esl_h"])
                    if cap_f.esr is not None or is_non_mlcc_dielectric(cap_m.get("dielectric")):
                        r = float(cap_m["esr_ohm"])
                cap = None
                esr_ohm, esl_h, spice_key, nominal_f = r, inductance, None, c
            else:
                cap = CapacitorModelSpec.from_dict(spec)
                esr_ohm, esl_h, spice_key, nominal_f = (
                    cap.esr_ohm,
                    cap.esl_h,
                    cap.spice,
                    cap.nominal_f,
                )
            try:
                p, q = pair(net, ref)
            except ValueError:
                continue
            if (p.net in active_islands and active_islands[p.net] != p.island) or (
                q is not None and q.net in active_islands and active_islands[q.net] != q.island
            ):
                continue

            def sample(port, array):
                m = grid.copper(port.net)
                vals = array if np.ndim(array) == 1 else m.node_values(array)
                return float(port.weights @ vals[port.cells])

            bias = sample(p, _node_voltage(fields[net])) - (
                sample(q, _node_voltage(fields[gnd])) if q else 0.0
            )
            temp_c = sample(p, temperature)
            derated = resolve_capacitor_derating(
                comp,
                nominal_f,
                bias,
                temperature_c=temp_c,
                model_spec=cap,
                c_at_bias=(c_at_bias or {}).get(ref),
            )
            if "srf_hz" not in derated:
                derated["srf_hz"] = (
                    1 / (2 * np.pi * np.sqrt(derated["effective_f"] * esl_h)) if esl_h else None
                )
            z = esr_ohm + s * esl_h + 1 / (s * derated["effective_f"])
            if spice_key:
                z = (
                    parse_spice(models["spice"][spice_key]).impedance(f)
                    + (1 / derated["effective_f"] - 1 / nominal_f) / s
                )
            ports.append((p, q))
            port_specs.append(
                ((net, ref, ()), None if ideal else (gnd, ref, ()))
            )
            base.append(0)
            admittance.append(1 / z)
            capacitors.append(dict(refdes=ref, impedance_ohm=abs(z).tolist(), **derated))
    package = models.get("packages", {}).get(load.refdes)
    if package:
        pkg = parse_touchstone(package["text"], package.get("ports"))
        roles = package.get("roles") or pkg.roles()
        if package.get("ball_pins") and len(package["ball_pins"]) != roles.count("pcb_balls"):
            raise ValueError("ball_pins must match the ordered pcb_balls ports")
        for pins in package.get("ball_pins", []):
            add_port_pair(
                (load.net, load.refdes, [pins]),
                None if ideal else (gnd, load.refdes, ()),
            )
            base.append(0)
            admittance.append(np.zeros_like(s))
    if len(ports) > 192:
        raise ValueError("Too many ports for the dense sweep")
    base = np.asarray(base)
    if not ideal:
        nets.append(gnd)

    ac_grid = grid
    ac_ports = ports
    all_est_cells = sum(len(grid.copper(n).copper_coords) for n in nets)
    n_cu_layers = max(1, len(board.copper_layers()))
    # Coupled 6L+ slabs have quadratically higher SuperLU fill-in per cell; scale target budget.
    ac_trigger = 6_500 if n_cu_layers >= 6 else 12_000
    ac_target = 5_200.0 if n_cu_layers >= 6 else 10_000.0
    max_ac_dx = 1.25 if n_cu_layers >= 6 else 1.2
    if "dx_mm" not in config and all_est_cells > ac_trigger:
        target_dx = min(
            max_ac_dx,
            max(grid.dx_mm, round(grid.dx_mm * math.sqrt(all_est_cells / ac_target), 3)),
        )
        cand_dxs: list[float] = []
        for frac in (1.0, 0.65, 0.32):
            d = round(grid.dx_mm + frac * (target_dx - grid.dx_mm), 3)
            if d > grid.dx_mm * 1.15 and d not in cand_dxs:
                cand_dxs.append(d)
        for cand_dx in cand_dxs:
            try:
                cand_grid = _get_ac_discretization(board, grid, cand_dx)
                cand_ports = []
                cand_islands: dict[str, tuple[str, int]] = {}
                for pos_s, neg_s in port_specs:
                    pe = contact(*pos_s, use_grid=cand_grid) if pos_s is not None else None
                    qe = contact(*neg_s, use_grid=cand_grid) if neg_s is not None else None
                    for end in (pe, qe):
                        if end is not None:
                            if end.net in cand_islands and cand_islands[end.net] != end.island:
                                raise ValueError("AC coarsened port split across islands")
                            cand_islands[end.net] = end.island
                    cand_ports.append((pe, qe))
                ac_grid = cand_grid
                ac_ports = cand_ports
                break
            except ValueError:
                continue

    # Use the uncontracted return below the VRM crossover, including the
    # first anchor above it so interpolation cannot alter the low-frequency path.
    depth = min(len(anchors), int(np.searchsorted(anchors, reg.loop_bandwidth_hz)) + 1)
    ac_est_cells = (
        all_est_cells
        if ac_grid is grid
        else sum(len(ac_grid.copper(n).copper_coords) for n in nets)
    )
    coarse = (
        config.get("near_rail", True)
        and not ideal
        and depth < len(anchors)
        and (ac_grid is grid or ac_est_cells > 12_000)
    )
    temp = float(temperature.mean())
    n_base_ports = len(ports)
    # Multi-load rail reuse: all sibling loads on the same rail share the exact same
    # copper admittance matrix Y(f) (probe ports have base=0). Solve them in one
    # multi-RHS factorization pass and slice per load on subsequent calls.
    can_share_rail = (
        not package
        and not config.get("probe_pins")
        and not config.get("probe_ground_pins")
        and not config.get("load_ref")
    )
    sibling_refs: list[str] = []
    if can_share_rail:
        seen_sibs = {load.refdes}
        for row in dc.get("loads") or ():
            if row.get("net") == load.net:
                sref = row.get("refdes")
                if sref and sref not in seen_sibs:
                    seen_sibs.add(sref)
                    sibling_refs.append(sref)
    shared_key = None
    if can_share_rail and sibling_refs:
        shared_key = (
            id(grid),
            id(dc),
            load.net,
            gnd,
            ideal,
            reg.refdes,
            round(float(reg.loop_bandwidth_hz), 3),
            tuple((lk.refdes, lk.input_net, lk.output_net) for lk in links),
            tuple(c["refdes"] for c in capacitors),
            tuple(np.round(anchors, 4).tolist()),
            bool(config.get("near_rail", True)),
            round(temp, 3),
            config.get("dx_mm"),
        )
    with _CACHE_LOCK:
        hit = _RAIL_CU_CACHE.get(shared_key) if shared_key is not None else None
        if hit is not None:
            _RAIL_CU_CACHE.move_to_end(shared_key)
    if hit is not None and hit[0] is grid and hit[1] is dc and load.refdes in hit[2]:
        probe_idx = hit[2][load.refdes]
        m_shared = hit[3]
        cu_shared = hit[4]
        keep_cols = [probe_idx, *range(1, m_shared)]
        cu = cu_shared[:, keep_cols, :][:, :, keep_cols]
        stats = dict(hit[5], shared_rail_cache_hit=True)
    else:
        probe_map: dict[str, int] = {load.refdes: 0}
        solve_ports = list(ac_ports)
        solve_base = base
        if shared_key is not None:
            ac_islands: dict[str, tuple[str, int]] = {}
            for pair_item in ac_ports:
                for end in pair_item:
                    if end is not None and end.net not in ac_islands:
                        ac_islands[end.net] = end.island
            extra_ports = []
            for sref in sibling_refs:
                if len(solve_ports) + len(extra_ports) >= 192:
                    break
                try:
                    pe = contact(load.net, sref, (), use_grid=ac_grid)
                    qe = None if ideal else contact(gnd, sref, (), use_grid=ac_grid)
                except ValueError:
                    continue
                if any(
                    end is not None and end.net in ac_islands and ac_islands[end.net] != end.island
                    for end in (pe, qe)
                ):
                    continue
                probe_map[sref] = len(solve_ports) + len(extra_ports)
                extra_ports.append((pe, qe))
            if extra_ports:
                solve_ports.extend(extra_ports)
                solve_base = np.r_[base, np.zeros(len(extra_ports), dtype=base.dtype)]

        cu_all, stats = _copper(
            ac_grid,
            board,
            nets,
            gnd,
            solve_ports,
            anchors,
            solve_base,
            coarse,
            temp,
            full_prefix=depth,
        )
        stats["dx_mm"] = ac_grid.dx_mm
        stats["dc_dx_mm"] = grid.dx_mm
        stats["requested_dx_mm"] = config.get("dx_mm")
        stats["full_return_anchors"] = len(anchors)
        if stats["coarse_anchors"]:
            low, full = _copper(
                ac_grid, board, nets, gnd, solve_ports, anchors[:depth], solve_base, False, temp
            )
            cu_all = np.concatenate((low, cu_all))
            stats["full_return_anchors"] = depth
            stats["full_return_workers"] = full["sweep_workers"]
            stats["full_return_unknowns"] = full["unknowns"]
        if shared_key is not None and len(probe_map) > 1:
            with _CACHE_LOCK:
                _RAIL_CU_CACHE[shared_key] = (
                    grid,
                    dc,
                    probe_map,
                    n_base_ports,
                    cu_all,
                    dict(stats),
                )
                while len(_RAIL_CU_CACHE) > 4:
                    _RAIL_CU_CACHE.popitem(last=False)
        cu = cu_all[:, :n_base_ports, :n_base_ports]

    delta = np.array(admittance).T - base
    balls = len(package.get("ball_pins", [])) if package else 0
    ports_of_interest = slice(-balls, None) if balls else slice(0, 1)
    with sweep_threads.limit():
        response = _interpolate_copper_response(f, anchors, cu, delta, ports=ports_of_interest)
    z = response if balls else response[:, 0, 0]
    if package:
        z = pkg.die_impedance(f, z, roles)
    w = s.imag
    out = dict(
        frequency_hz=f.tolist(),
        z_ohm=abs(z).tolist(),
        resistance_ohm=z.real.tolist(),
        reactance_ohm=z.imag.tolist(),
        phase_deg=np.angle(z, deg=True).tolist(),
        leq_h=(np.maximum(0, z.imag) / w).tolist(),
        ceq_f=np.divide(-1, w * z.imag, out=np.zeros_like(w), where=z.imag < 0).tolist(),
        capacitors=capacitors,
        mesh=stats,
        die_probe=bool(package),
        bandwidth_hz=reg.loop_bandwidth_hz,
    )
    if load.load_step:
        step = load.load_step
        out["transient"] = step_response(
            f,
            z,
            step.step_a * np.sign(reg.voltage_v),
            step.slew_a_per_us,
            reg.loop_bandwidth_hz,
            config.get("phase_margin_deg", 60),
            reg.load_line_ohm,
        )
    return out
