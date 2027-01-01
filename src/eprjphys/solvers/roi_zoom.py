"""Two-level Hotspot ROI local zoom-in submodel for 2.5D DC IR-Drop accuracy on fine features."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_ir_core import (
    CachedDCIRModel,
    DcIr25DResult,
    TerminalSpec,
    _extract_top_hotspots,
    _solve_spd_system,
    build_board_layer_specs,
    resolve_board_terminals,
)
from eprjphys.solvers.dc_types import (
    ContactCalibration,
    CoupledRoiConfig,
    Roi3DConfig,
    RoiBcMode,
    RoiBox,
    RoiRefinedIrResult,
    RoiSubmodelResult,
)
from eprjphys.solvers.field_operator import DirichletPattern
from eprjphys.solvers.mesh_25d import CopperMesh, EmptyCopperError
from eprjphys.solvers.mesh_geometry import terminal_to_mask


def _grid_bounds(res: DcIr25DResult) -> tuple[float, float, float, float]:
    return (
        float(res.x_coords_mm[0] - 0.5 * res.dx_mm),
        float(res.y_coords_mm[0] - 0.5 * res.dy_mm),
        float(res.x_coords_mm[-1] + 0.5 * res.dx_mm),
        float(res.y_coords_mm[-1] + 0.5 * res.dy_mm),
    )


def _merge_boxes(boxes: list[RoiBox], gap_mm: float = 0.0) -> list[RoiBox]:
    """Iteratively merge overlapping or nearly-touching ROI boxes."""
    if not boxes:
        return []
    merged = list(boxes)
    changed = True
    while changed:
        changed = False
        out: list[RoiBox] = []
        used = [False] * len(merged)
        for i in range(len(merged)):
            if used[i]:
                continue
            cur = merged[i]
            used[i] = True
            for j in range(i + 1, len(merged)):
                if used[j]:
                    continue
                other = merged[j]
                if not (
                    cur.xmax_mm + gap_mm < other.xmin_mm
                    or other.xmax_mm + gap_mm < cur.xmin_mm
                    or cur.ymax_mm + gap_mm < other.ymin_mm
                    or other.ymax_mm + gap_mm < cur.ymin_mm
                ):
                    top_j = max(cur.coarse_peak_j_a_per_mm2, other.coarse_peak_j_a_per_mm2)
                    top_layer = (
                        cur.hotspot_layer
                        if cur.coarse_peak_j_a_per_mm2 >= other.coarse_peak_j_a_per_mm2
                        else other.hotspot_layer
                    )
                    reason = cur.reason if cur.reason == other.reason else "hotspot+narrow_trace"
                    cur = RoiBox(
                        xmin_mm=min(cur.xmin_mm, other.xmin_mm),
                        ymin_mm=min(cur.ymin_mm, other.ymin_mm),
                        xmax_mm=max(cur.xmax_mm, other.xmax_mm),
                        ymax_mm=max(cur.ymax_mm, other.ymax_mm),
                        reason=reason,
                        coarse_peak_j_a_per_mm2=top_j,
                        hotspot_layer=top_layer,
                    )
                    used[j] = True
                    changed = True
            out.append(cur)
        merged = out
    return merged


def select_hotspot_rois(
    board: BoardGeometry,
    net: str,
    coarse_result: DcIr25DResult,
    *,
    max_rois: int = 3,
    roi_half_size_mm: float | None = None,
    min_trace_width_ratio: float = 1.2,
) -> list[RoiBox]:
    """Identify local hotspot & narrow-trace bottleneck bounding boxes from a coarse solve."""
    if max_rois <= 0:
        return []

    g_xmin, g_ymin, g_xmax, g_ymax = _grid_bounds(coarse_result)
    dx_c = coarse_result.dx_mm
    dy_c = coarse_result.dy_mm
    step_c = max(dx_c, dy_c)
    half_sz = float(roi_half_size_mm) if roi_half_size_mm is not None else max(3.5 * step_c, 2.5)
    candidates: list[RoiBox] = []

    def _clamp(
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        reason: str,
        peak_j: float,
        layer: str,
    ) -> RoiBox | None:
        cx0 = max(g_xmin, x0)
        cy0 = max(g_ymin, y0)
        cx1 = min(g_xmax, x1)
        cy1 = min(g_ymax, y1)
        if cx1 - cx0 < dx_c or cy1 - cy0 < dy_c:
            return None
        return RoiBox(
            xmin_mm=cx0,
            ymin_mm=cy0,
            xmax_mm=cx1,
            ymax_mm=cy1,
            reason=reason,
            coarse_peak_j_a_per_mm2=peak_j,
            hotspot_layer=layer,
        )

    # 1. Narrow traces on this net whose width is under-resolved by the coarse grid.
    peak_j_global = max(coarse_result.peak_current_density_a_per_mm2, 1.0e-9)
    layer_idx_map = {name: i for i, name in enumerate(coarse_result.layer_names)}
    pad_margin = max(2.0 * step_c, 1.2)
    for tr in board.traces_on_net(net):
        if tr.width_mm <= 0.0 or tr.width_mm >= step_c * min_trace_width_ratio:
            continue
        l_i = layer_idx_map.get(tr.layer)
        if l_i is None:
            continue
        tx0 = min(tr.start_mm[0], tr.end_mm[0])
        tx1 = max(tr.start_mm[0], tr.end_mm[0])
        ty0 = min(tr.start_mm[1], tr.end_mm[1])
        ty1 = max(tr.start_mm[1], tr.end_mm[1])

        x_sel = (coarse_result.x_coords_mm >= tx0 - dx_c) & (
            coarse_result.x_coords_mm <= tx1 + dx_c
        )
        y_sel = (coarse_result.y_coords_mm >= ty0 - dy_c) & (
            coarse_result.y_coords_mm <= ty1 + dy_c
        )
        if not np.any(x_sel) or not np.any(y_sel):
            continue
        sub_j = coarse_result.current_density_a_per_mm2[l_i][np.ix_(y_sel, x_sel)]
        finite = sub_j[np.isfinite(sub_j)]
        tr_peak_j = float(np.max(finite)) if finite.size > 0 else 0.0
        if tr_peak_j < 0.05 * peak_j_global:
            continue

        # Clamp very long traces around their highest-J region so fine ROI stays compact.
        max_span = max(16.0 * step_c, 12.0)
        bx0, bx1 = tx0 - pad_margin, tx1 + pad_margin
        by0, by1 = ty0 - pad_margin, ty1 + pad_margin
        if (bx1 - bx0) > max_span or (by1 - by0) > max_span:
            cx_mid = 0.5 * (tx0 + tx1)
            cy_mid = 0.5 * (ty0 + ty1)
            bx0 = max(bx0, cx_mid - 0.5 * max_span)
            bx1 = min(bx1, cx_mid + 0.5 * max_span)
            by0 = max(by0, cy_mid - 0.5 * max_span)
            by1 = min(by1, cy_mid + 0.5 * max_span)
        rb = _clamp(bx0, by0, bx1, by1, "narrow_trace", tr_peak_j, tr.layer)
        if rb is not None:
            candidates.append(rb)

    # 2. Top current-density hotspots from coarse solve.
    for hs in coarse_result.hotspots[: max(max_rois * 2, 4)]:
        rb = _clamp(
            hs.x_mm - half_sz,
            hs.y_mm - half_sz,
            hs.x_mm + half_sz,
            hs.y_mm + half_sz,
            "hotspot",
            hs.current_density_a_per_mm2,
            hs.layer,
        )
        if rb is not None:
            candidates.append(rb)

    merged = _merge_boxes(candidates, gap_mm=0.5 * step_c)
    merged.sort(key=lambda b: (-b.coarse_peak_j_a_per_mm2, b.xmin_mm, b.ymin_mm))
    return merged[:max_rois]


def _interp_coarse_voltage(
    coarse_result: DcIr25DResult,
    l_idx: int,
    x_mm: float,
    y_mm: float,
) -> float | None:
    """Bilinearly interpolate coarse voltage on layer *l_idx* at `(x_mm, y_mm)`."""
    xs = coarse_result.x_coords_mm
    ys = coarse_result.y_coords_mm
    v_layer = coarse_result.voltage_v[l_idx]
    act_layer = coarse_result.active_mask[l_idx]
    nx_c = len(xs)
    ny_c = len(ys)

    c_hi = int(np.searchsorted(xs, x_mm))
    r_hi = int(np.searchsorted(ys, y_mm))
    c0 = max(0, min(c_hi - 1, nx_c - 1))
    c1 = max(0, min(c_hi, nx_c - 1))
    r0 = max(0, min(r_hi - 1, ny_c - 1))
    r1 = max(0, min(r_hi, ny_c - 1))

    tx = (x_mm - xs[c0]) / (xs[c1] - xs[c0]) if c1 != c0 else 0.0
    ty = (y_mm - ys[r0]) / (ys[r1] - ys[r0]) if r1 != r0 else 0.0
    tx = float(np.clip(tx, 0.0, 1.0))
    ty = float(np.clip(ty, 0.0, 1.0))

    corners = [
        (r0, c0, (1.0 - tx) * (1.0 - ty)),
        (r0, c1, tx * (1.0 - ty)),
        (r1, c0, (1.0 - tx) * ty),
        (r1, c1, tx * ty),
    ]
    w_sum = 0.0
    v_sum = 0.0
    for rr, cc, w in corners:
        if act_layer[rr, cc] and np.isfinite(v_layer[rr, cc]):
            v_sum += w * float(v_layer[rr, cc])
            w_sum += w
    if w_sum > 1.0e-12:
        return v_sum / w_sum

    # Fallback: nearest active coarse cell within 1.5 coarse cells.
    c_near = int(np.clip(np.argmin(np.abs(xs - x_mm)), 0, nx_c - 1))
    r_near = int(np.clip(np.argmin(np.abs(ys - y_mm)), 0, ny_c - 1))
    best_v: float | None = None
    best_d2 = (1.6 * max(coarse_result.dx_mm, coarse_result.dy_mm)) ** 2
    for rr in range(max(0, r_near - 2), min(ny_c, r_near + 3)):
        for cc in range(max(0, c_near - 2), min(nx_c, c_near + 3)):
            if act_layer[rr, cc] and np.isfinite(v_layer[rr, cc]):
                d2 = float((xs[cc] - x_mm) ** 2 + (ys[rr] - y_mm) ** 2)
                if d2 <= best_d2:
                    best_d2 = d2
                    best_v = float(v_layer[rr, cc])
    return best_v


def _choose_fine_spacing(
    board: BoardGeometry,
    net: str,
    roi_box: RoiBox,
    dx_coarse_mm: float,
    dy_coarse_mm: float,
    n_layers: int,
    dx_fine_mm: float | None,
    dy_fine_mm: float | None,
    max_roi_cells: int = 120_000,
) -> tuple[float, float]:
    if dx_fine_mm is not None and dy_fine_mm is not None:
        dfx, dfy = float(dx_fine_mm), float(dy_fine_mm)
    elif dx_fine_mm is not None:
        dfx = dfy = float(dx_fine_mm)
    else:
        narrow_widths: list[float] = []
        for tr in board.traces_on_net(net):
            if tr.width_mm <= 0.0:
                continue
            tx0, ty0 = tr.start_mm
            tx1, ty1 = tr.end_mm
            if (
                max(tx0, tx1) >= roi_box.xmin_mm
                and min(tx0, tx1) <= roi_box.xmax_mm
                and max(ty0, ty1) >= roi_box.ymin_mm
                and min(ty0, ty1) <= roi_box.ymax_mm
            ):
                narrow_widths.append(tr.width_mm)
        base_fine = min(0.1, min(dx_coarse_mm, dy_coarse_mm) / 4.0)
        if narrow_widths:
            min_w = min(narrow_widths)
            # Ensure >= 3 fine cells across narrowest trace inside ROI (down to 0.04 mm).
            base_fine = min(base_fine, max(min_w / 3.0, 0.04))
        dfx = dfy = max(base_fine, 0.04)

    # Guard ROI grid cell count so local submodel always solves fast.
    nx_est = max(1, int(math.ceil(roi_box.width_mm / dfx)))
    ny_est = max(1, int(math.ceil(roi_box.height_mm / dfy)))
    total = n_layers * nx_est * ny_est
    if total > max_roi_cells:
        scale = math.sqrt(total / float(max_roi_cells)) * 1.02
        dfx *= scale
        dfy *= scale
    return dfx, dfy


def _solve_single_roi(
    board: BoardGeometry,
    net: str,
    coarse_result: DcIr25DResult,
    roi_index: int,
    roi_box: RoiBox,
    resolved_sources: Sequence[TerminalSpec],
    resolved_sinks: Sequence[TerminalSpec],
    *,
    dx_fine_mm: float | None,
    dy_fine_mm: float | None,
    temp_c: float | np.ndarray,
    subtract_foreign_via_antipads: bool,
    antipad_clearance_mm: float,
    default_board_thickness_mm: float,
    top_n_hotspots: int,
    solver: str,
    bc_mode: RoiBcMode,
    max_grid_cells: int,
) -> RoiSubmodelResult | None:
    """Build and solve a refined local 2.5D FVM submodel on *roi_box*."""
    # Snap ROI bounds cleanly to coarse cell faces so coarse boundary flux crossings align!
    xs_c = coarse_result.x_coords_mm
    ys_c = coarse_result.y_coords_mm
    dx_c = coarse_result.dx_mm
    dy_c = coarse_result.dy_mm
    x0_grid = float(xs_c[0] - 0.5 * dx_c)
    y0_grid = float(ys_c[0] - 0.5 * dy_c)
    n_layers, ny_c, nx_c = coarse_result.voltage_v.shape

    c_start = int(np.clip(math.floor((roi_box.xmin_mm - x0_grid) / dx_c), 0, nx_c - 1))
    c_end = int(np.clip(math.ceil((roi_box.xmax_mm - x0_grid) / dx_c), c_start + 1, nx_c))
    r_start = int(np.clip(math.floor((roi_box.ymin_mm - y0_grid) / dy_c), 0, ny_c - 1))
    r_end = int(np.clip(math.ceil((roi_box.ymax_mm - y0_grid) / dy_c), r_start + 1, ny_c))

    snapped_box = RoiBox(
        xmin_mm=x0_grid + c_start * dx_c,
        ymin_mm=y0_grid + r_start * dy_c,
        xmax_mm=x0_grid + c_end * dx_c,
        ymax_mm=y0_grid + r_end * dy_c,
        reason=roi_box.reason,
        coarse_peak_j_a_per_mm2=roi_box.coarse_peak_j_a_per_mm2,
        hotspot_layer=roi_box.hotspot_layer,
    )

    coarse_roi_active = coarse_result.active_mask[:, r_start:r_end, c_start:c_end]
    if not np.any(coarse_roi_active):
        return None

    coarse_v_sub = coarse_result.voltage_v[:, r_start:r_end, c_start:c_end][coarse_roi_active]
    coarse_j_sub = coarse_result.current_density_a_per_mm2[:, r_start:r_end, c_start:c_end][
        coarse_roi_active
    ]
    coarse_roi_drop_mv = float((np.max(coarse_v_sub) - np.min(coarse_v_sub)) * 1.0e3)
    coarse_peak_j = float(np.nanmax(coarse_j_sub)) if coarse_j_sub.size > 0 else 0.0
    coarse_roi_joule = float(
        np.sum(coarse_result.joule_power_map_w[:, r_start:r_end, c_start:c_end])
    )

    dfx, dfy = _choose_fine_spacing(
        board,
        net,
        snapped_box,
        dx_c,
        dy_c,
        n_layers,
        dx_fine_mm,
        dy_fine_mm,
    )

    # Extract clipped board copper specs & vias for the ROI.
    layer_specs, net_vias = build_board_layer_specs(
        board,
        net,
        subtract_foreign_via_antipads=subtract_foreign_via_antipads,
        antipad_clearance_mm=antipad_clearance_mm,
        default_board_thickness_mm=default_board_thickness_mm,
        clip_bounds_mm=(
            snapped_box.xmin_mm,
            snapped_box.ymin_mm,
            snapped_box.xmax_mm,
            snapped_box.ymax_mm,
        ),
    )

    nx_f = max(2, int(math.ceil(snapped_box.width_mm / dfx - 1.0e-9)))
    ny_f = max(2, int(math.ceil(snapped_box.height_mm / dfy - 1.0e-9)))
    # Re-adjust dfx/dfy slightly so fine grid aligns EXACTLY with snapped_box bounds.
    dfx = snapped_box.width_mm / float(nx_f)
    dfy = snapped_box.height_mm / float(ny_f)
    try:
        mesh = CopperMesh.from_specs(
            layer_specs,
            net_vias,
            dx_mm=dfx,
            dy_mm=dfy,
            bounds_mm=(
                snapped_box.xmin_mm,
                snapped_box.ymin_mm,
                snapped_box.xmax_mm,
                snapped_box.ymax_mm,
            ),
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells,
        )
    except EmptyCopperError:
        return None
    xs_f, ys_f = mesh.x_coords_mm, mesh.y_coords_mm
    layer_names = mesh.layer_names
    layer_index = {name: i for i, name in enumerate(layer_names)}
    thicknesses_m, layer_z_mm = mesh.thicknesses_m, mesh.layer_z_mm
    copper_mask = mesh.copper_mask

    # Compute local temperature field on fine grid.
    if np.ndim(temp_c) == 0:
        temp_val = float(temp_c)
        temp_fine = np.full((n_layers, ny_f, nx_f), temp_val, dtype=np.float64)
        temp_coarse_arr = np.full((n_layers, ny_c, nx_c), temp_val, dtype=np.float64)
    else:
        temp_coarse_arr = np.asarray(temp_c, dtype=np.float64)
        # Nearest-neighbor sample coarse temperature onto fine grid.
        r_map = np.clip(np.floor((ys_f - y0_grid) / dy_c).astype(np.int64), 0, ny_c - 1)
        c_map = np.clip(np.floor((xs_f - x0_grid) / dx_c).astype(np.int64), 0, nx_c - 1)
        temp_fine = temp_coarse_arr[:, r_map, :][:, :, c_map].astype(np.float64)

    # Extract exact coarse boundary face fluxes crossing the 4 snapped ROI boundaries!
    # For each face (side, l_i, coarse_idx), compute I_in > 0 (inflow) or I_in < 0 (outflow).
    rho_20 = copper_resistivity(20.0)
    sigma_c = 1.0 / (rho_20 * (1.0 + CU_ALPHA_20C * (temp_coarse_arr - 20.0)))
    dx_c_m = mm_to_m(dx_c)
    dy_c_m = mm_to_m(dy_c)

    # Map fine perimeter cells to coarse crossing boundary faces.
    dirichlet_mask = np.zeros((n_layers, ny_f, nx_f), dtype=bool)
    dirichlet_val = np.full((n_layers, ny_f, nx_f), np.nan, dtype=np.float64)
    outflow_inj = np.zeros((n_layers, ny_f, nx_f), dtype=np.float64)  # positive = current extracted

    # Keep internal original voltage sources inside ROI.
    for src in resolved_sources:
        if src.layer not in layer_index or src.voltage_v is None:
            continue
        l_i = layer_index[src.layer]
        t_mask = terminal_to_mask(src.region, xs_f, ys_f, dfx, dfy) & copper_mask[l_i]
        # Verify terminal geometry actually intersects snapped_box before applying fallback_nearest.
        if np.any(t_mask):
            # Check center distance to snapped_box to ignore sources outside ROI.
            c_t = (
                terminal_to_mask(src.region, xs_c, ys_c, dx_c, dy_c)
                & coarse_result.active_mask[l_i]
            )
            in_roi_c = c_t[r_start:r_end, c_start:c_end]
            if np.any(in_roi_c):
                dirichlet_mask[l_i] |= t_mask
                dirichlet_val[l_i, t_mask] = float(src.voltage_v)

    # Keep internal original current sinks inside ROI (proportional to fraction inside ROI).
    internal_sinks_fine: list[tuple[TerminalSpec, int, np.ndarray, float]] = []
    for snk in resolved_sinks:
        if snk.layer not in layer_index or snk.current_a is None:
            continue
        l_i = layer_index[snk.layer]
        c_t = terminal_to_mask(snk.region, xs_c, ys_c, dx_c, dy_c) & coarse_result.active_mask[l_i]
        n_total_c = int(np.count_nonzero(c_t))
        if n_total_c == 0:
            continue
        n_in_c = int(np.count_nonzero(c_t[r_start:r_end, c_start:c_end]))
        if n_in_c == 0:
            continue
        frac = float(n_in_c) / float(n_total_c)
        f_mask = terminal_to_mask(snk.region, xs_f, ys_f, dfx, dfy) & copper_mask[l_i]
        f_mask &= ~dirichlet_mask[l_i]
        if np.any(f_mask):
            i_eff = float(snk.current_a) * frac
            outflow_inj[l_i, f_mask] += i_eff / float(np.count_nonzero(f_mask))
            internal_sinks_fine.append((snk, l_i, f_mask, i_eff))

    # Process the 4 perimeter sides of the snapped ROI.
    # For each coarse cell on the boundary that has an active coarse neighbor OUTSIDE the ROI:
    # - Compute exact coarse FVM current crossing into ROI across that face.
    # - Under `flux_matched`: inflow faces -> Dirichlet V_coarse; outflow faces -> Neumann I_out.
    # - Under `dirichlet`: all crossing faces -> Dirichlet V_coarse.
    has_outflow_faces = False
    outflow_face_cells: list[tuple[int, np.ndarray, np.ndarray]] = []

    def _assign_dirichlet_cells(l_i: int, r_idx_arr: np.ndarray, c_idx_arr: np.ndarray) -> None:
        for rf, cf in zip(r_idx_arr, c_idx_arr, strict=True):
            if not copper_mask[l_i, rf, cf]:
                continue
            v_interp = _interp_coarse_voltage(coarse_result, l_i, float(xs_f[cf]), float(ys_f[rf]))
            if v_interp is not None:
                dirichlet_mask[l_i, rf, cf] = True
                dirichlet_val[l_i, rf, cf] = v_interp

    # Helper to process one crossing boundary face.
    def _process_face(
        l_i: int,
        r_in: int,
        c_in: int,
        r_out: int,
        c_out: int,
        is_x_face: bool,
        fine_r_indices: np.ndarray,
        fine_c_indices: np.ndarray,
    ) -> None:
        nonlocal has_outflow_faces
        if not (
            coarse_result.active_mask[l_i, r_in, c_in]
            and coarse_result.active_mask[l_i, r_out, c_out]
        ):
            return
        # Find fine copper cells along this face segment.
        cu_hits = [
            (int(rf), int(cf))
            for rf, cf in zip(fine_r_indices, fine_c_indices, strict=True)
            if copper_mask[l_i, int(rf), int(cf)]
        ]
        if not cu_hits:
            return
        r_hits = np.array([h[0] for h in cu_hits], dtype=np.int64)
        c_hits = np.array([h[1] for h in cu_hits], dtype=np.int64)

        s1 = float(sigma_c[l_i, r_in, c_in])
        s2 = float(sigma_c[l_i, r_out, c_out])
        s_harm = (2.0 * s1 * s2) / (s1 + s2)
        g_face = (
            s_harm
            * float(thicknesses_m[l_i])
            * ((dy_c_m / dx_c_m) if is_x_face else (dx_c_m / dy_c_m))
        )
        scale = coarse_result.conductance_scale
        if scale is not None:
            fa = float(scale[l_i, r_in, c_in])
            fb = float(scale[l_i, r_out, c_out])
            g_face *= 2.0 * fa * fb / (fa + fb)
        v_in = float(coarse_result.voltage_v[l_i, r_in, c_in])
        v_out = float(coarse_result.voltage_v[l_i, r_out, c_out])
        i_into_roi = g_face * (v_out - v_in)

        if bc_mode == "flux_matched" and i_into_roi < -1.0e-12:
            has_outflow_faces = True
            i_out = -i_into_roi
            # Only inject outflow on non-Dirichlet cells.
            non_dir = ~dirichlet_mask[l_i, r_hits, c_hits]
            if np.any(non_dir):
                rr_nd = r_hits[non_dir]
                cc_nd = c_hits[non_dir]
                outflow_inj[l_i, rr_nd, cc_nd] += i_out / float(len(rr_nd))
                outflow_face_cells.append((l_i, rr_nd, cc_nd))
        else:
            _assign_dirichlet_cells(l_i, r_hits, c_hits)

    # Precompute mapping from coarse row/col index to fine row/col slices.
    fine_rows_for_c = [
        np.flatnonzero(
            (ys_f >= y0_grid + rc * dy_c - 1.0e-9) & (ys_f <= y0_grid + (rc + 1) * dy_c + 1.0e-9)
        )
        for rc in range(r_start, r_end)
    ]
    fine_cols_for_c = [
        np.flatnonzero(
            (xs_f >= x0_grid + cc * dx_c - 1.0e-9) & (xs_f <= x0_grid + (cc + 1) * dx_c + 1.0e-9)
        )
        for cc in range(c_start, c_end)
    ]

    for l_i in range(n_layers):
        # Left face (c_start, neighbor c_start - 1) -> fine col 0
        if c_start > 0:
            for idx_r, rc in enumerate(range(r_start, r_end)):
                f_rs = fine_rows_for_c[idx_r]
                if f_rs.size > 0:
                    _process_face(
                        l_i, rc, c_start, rc, c_start - 1, True, f_rs, np.zeros_like(f_rs)
                    )
        # Right face (c_end - 1, neighbor c_end) -> fine col nx_f - 1
        if c_end < nx_c:
            for idx_r, rc in enumerate(range(r_start, r_end)):
                f_rs = fine_rows_for_c[idx_r]
                if f_rs.size > 0:
                    _process_face(
                        l_i,
                        rc,
                        c_end - 1,
                        rc,
                        c_end,
                        True,
                        f_rs,
                        np.full_like(f_rs, nx_f - 1),
                    )
        # Bottom face (r_start, neighbor r_start - 1) -> fine row 0
        if r_start > 0:
            for idx_c, cc in enumerate(range(c_start, c_end)):
                f_cs = fine_cols_for_c[idx_c]
                if f_cs.size > 0:
                    _process_face(
                        l_i, r_start, cc, r_start - 1, cc, False, np.zeros_like(f_cs), f_cs
                    )
        # Top face (r_end - 1, neighbor r_end) -> fine row ny_f - 1
        if r_end < ny_c:
            for idx_c, cc in enumerate(range(c_start, c_end)):
                f_cs = fine_cols_for_c[idx_c]
                if f_cs.size > 0:
                    _process_face(
                        l_i,
                        r_end - 1,
                        cc,
                        r_end,
                        cc,
                        False,
                        np.full_like(f_cs, ny_f - 1),
                        f_cs,
                    )

    # Safety: if no Dirichlet cells were found (e.g. ROI touches board outer edge with no source),
    # fall back to converting outflow boundary faces to Dirichlet.
    if not np.any(dirichlet_mask):
        for l_i, r_hits, c_hits in outflow_face_cells:
            outflow_inj[l_i, r_hits, c_hits] = 0.0
            _assign_dirichlet_cells(l_i, r_hits, c_hits)
        if not np.any(dirichlet_mask):
            return None

    # Build fine-grid FVM topology & solve directly (with exact Dirichlet + Neumann BCs).
    copper_coords, cell_id = mesh.copper_coords, mesh.cell_id
    n_copper = len(copper_coords)
    dx_f_m, dy_f_m = mm_to_m(dfx), mm_to_m(dfy)
    sigma_f, g_x, g_y, g_via, _ = mesh.conductances(temp_fine)
    all_u = np.concatenate([mesh.u_x, mesh.u_y, mesh.u_via])
    all_v = np.concatenate([mesh.v_x, mesh.v_y, mesh.v_via])
    all_g = np.concatenate([g_x, g_y, g_via])
    n_comp, labels = mesh.n_comp, mesh.labels

    # Ensure every component with outflow has a Dirichlet reference; drop unreferenced islands.
    dir_cids = cell_id[dirichlet_mask]
    active_labels = set(int(labels[cid]) for cid in dir_cids)
    # If any outflow face lies on a component without Dirichlet, pin its boundary to Dirichlet.
    for l_i, r_hits, c_hits in outflow_face_cells:
        for rf, cf in zip(r_hits, c_hits, strict=True):
            cid = int(cell_id[l_i, rf, cf])
            if cid >= 0 and int(labels[cid]) not in active_labels:
                v_interp = _interp_coarse_voltage(
                    coarse_result, l_i, float(xs_f[cf]), float(ys_f[rf])
                )
                if v_interp is not None:
                    outflow_inj[l_i, rf, cf] = 0.0
                    dirichlet_mask[l_i, rf, cf] = True
                    dirichlet_val[l_i, rf, cf] = v_interp
                    active_labels.add(int(labels[cid]))

    dir_cids = cell_id[dirichlet_mask]
    active_flags = np.isin(labels, list(active_labels))
    active_mask = np.zeros((n_layers, ny_f, nx_f), dtype=bool)
    act_coords = copper_coords[active_flags]
    active_mask[act_coords[:, 0], act_coords[:, 1], act_coords[:, 2]] = True

    is_dir = np.zeros(n_copper, dtype=bool)
    is_dir[dir_cids] = True
    dir_val_1d = np.zeros(n_copper, dtype=np.float64)
    dir_val_1d[dir_cids] = dirichlet_val[dirichlet_mask]

    unk_flags = active_flags & (~is_dir)
    unk_cids = np.flatnonzero(unk_flags)
    n_unk = len(unk_cids)
    unk_idx = np.full(n_copper, -1, dtype=np.int64)
    unk_idx[unk_cids] = np.arange(n_unk, dtype=np.int64)

    cell_inj = np.zeros(n_copper, dtype=np.float64)
    cell_inj[:] = -outflow_inj[copper_mask]

    edge_act = active_flags[all_u] & active_flags[all_v]
    eu = all_u[edge_act]
    ev = all_v[edge_act]
    eg = all_g[edge_act]
    pattern = DirichletPattern(eu, ev, unk_idx, dir_val_1d)
    mat_csr, rhs = pattern.assemble(eg, cell_inj[unk_cids])

    sol_unk, solver_used, res_norm = _solve_spd_system(
        mat_csr, rhs, solver=solver, amg_threshold=4_000
    )

    cell_v = np.full(n_copper, np.nan, dtype=np.float64)
    cell_v[dir_cids] = dir_val_1d[dir_cids]
    cell_v[unk_cids] = sol_unk

    voltage_f = np.full((n_layers, ny_f, nx_f), np.nan, dtype=np.float64)
    voltage_f[active_mask] = cell_v[active_flags]

    edge_dv = cell_v[eu] - cell_v[ev]
    edge_p = eg * edge_dv * edge_dv
    fine_joule_w = float(np.sum(edge_p))

    cell_joule = np.zeros(n_copper, dtype=np.float64)
    np.add.at(cell_joule, eu, 0.5 * edge_p)
    np.add.at(cell_joule, ev, 0.5 * edge_p)
    joule_map_f = np.zeros((n_layers, ny_f, nx_f), dtype=np.float64)
    joule_map_f[copper_mask] = cell_joule

    # Vectorized in-plane |J| on fine grid.
    j_mag_f = np.full((n_layers, ny_f, nx_f), np.nan, dtype=np.float64)
    jx_sum = np.zeros((n_layers, ny_f, nx_f), dtype=np.float64)
    jx_cnt = np.zeros((n_layers, ny_f, nx_f), dtype=np.int8)
    valid_dx = active_mask[:, :, :-1] & active_mask[:, :, 1:]
    if np.any(valid_dx):
        dv_x = voltage_f[:, :, 1:] - voltage_f[:, :, :-1]
        s_hx = (
            2.0 * sigma_f[:, :, :-1] * sigma_f[:, :, 1:] / (sigma_f[:, :, :-1] + sigma_f[:, :, 1:])
        )
        jx_e = np.where(valid_dx, -s_hx * dv_x / dx_f_m, 0.0)
        jx_sum[:, :, :-1] += jx_e
        jx_cnt[:, :, :-1] += valid_dx.astype(np.int8)
        jx_sum[:, :, 1:] += jx_e
        jx_cnt[:, :, 1:] += valid_dx.astype(np.int8)

    jy_sum = np.zeros((n_layers, ny_f, nx_f), dtype=np.float64)
    jy_cnt = np.zeros((n_layers, ny_f, nx_f), dtype=np.int8)
    valid_dy = active_mask[:, :-1, :] & active_mask[:, 1:, :]
    if np.any(valid_dy):
        dv_y = voltage_f[:, 1:, :] - voltage_f[:, :-1, :]
        s_hy = (
            2.0 * sigma_f[:, :-1, :] * sigma_f[:, 1:, :] / (sigma_f[:, :-1, :] + sigma_f[:, 1:, :])
        )
        jy_e = np.where(valid_dy, -s_hy * dv_y / dy_f_m, 0.0)
        jy_sum[:, :-1, :] += jy_e
        jy_cnt[:, :-1, :] += valid_dy.astype(np.int8)
        jy_sum[:, 1:, :] += jy_e
        jy_cnt[:, 1:, :] += valid_dy.astype(np.int8)

    jx_c = jx_sum / np.maximum(jx_cnt, 1)
    jy_c = jy_sum / np.maximum(jy_cnt, 1)
    j_mag_f[active_mask] = np.hypot(jx_c[active_mask], jy_c[active_mask]) * 1.0e-6

    v_act_f = voltage_f[active_mask]
    v_max_f = float(np.max(v_act_f))
    v_min_f = float(np.min(v_act_f))
    fine_roi_drop_mv = (v_max_f - v_min_f) * 1.0e3
    delta_v_corr_mv = fine_roi_drop_mv - coarse_roi_drop_mv

    # Exclude 1-cell corner singularity at imposed boundary faces when reporting peak J
    # if interior cells exist; otherwise use full active mask.
    interior_mask = active_mask.copy()
    if ny_f >= 4 and nx_f >= 4:
        interior_mask[:, 0, :] = False
        interior_mask[:, -1, :] = False
        interior_mask[:, :, 0] = False
        interior_mask[:, :, -1] = False
    j_eval_mask = interior_mask if np.any(interior_mask) else active_mask
    fine_peak_j = (
        float(np.nanmax(j_mag_f[j_eval_mask])) if np.any(np.isfinite(j_mag_f[j_eval_mask])) else 0.0
    )

    src_out_u = is_dir[eu] & (~is_dir[ev])
    src_out_v = is_dir[ev] & (~is_dir[eu])
    fine_src_i = float(
        np.sum(eg[src_out_u] * (cell_v[eu[src_out_u]] - cell_v[ev[src_out_u]]))
        + np.sum(eg[src_out_v] * (cell_v[ev[src_out_v]] - cell_v[eu[src_out_v]]))
    )
    total_out_i = float(np.sum(outflow_inj[active_mask & (~dirichlet_mask)]))
    eff_i = max(abs(fine_src_i), abs(total_out_i))
    eff_r = fine_joule_w / (eff_i * eff_i) if eff_i > 1.0e-12 else 0.0

    hotspots_f = _extract_top_hotspots(
        layer_names=layer_names,
        x_coords_mm=xs_f,
        y_coords_mm=ys_f,
        dx_mm=dfx,
        dy_mm=dfy,
        j_mag=np.where(j_eval_mask, j_mag_f, np.nan),
        voltage_v=voltage_f,
        joule_map_w=joule_map_f,
        v_ref=coarse_result.reference_voltage_v,
        top_n=min(top_n_hotspots, 5),
        min_separation_mm=max(2.0 * max(dfx, dfy), 0.3),
    )

    fine_result = DcIr25DResult(
        layer_names=layer_names,
        layer_thicknesses_m=tuple(float(t) for t in thicknesses_m),
        layer_z_mm=layer_z_mm,
        x_coords_mm=xs_f,
        y_coords_mm=ys_f,
        dx_mm=dfx,
        dy_mm=dfy,
        copper_mask=copper_mask,
        active_mask=active_mask,
        voltage_v=voltage_f,
        current_density_a_per_mm2=j_mag_f,
        joule_power_map_w=joule_map_f,
        max_ir_drop_v=(v_max_f - v_min_f),
        sink_avg_ir_drop_v=(v_max_f - v_min_f),
        effective_resistance_ohm=eff_r,
        total_current_a=eff_i,
        source_current_a=fine_src_i,
        joule_power_w=fine_joule_w,
        peak_current_density_a_per_mm2=fine_peak_j,
        active_cell_count=int(np.count_nonzero(active_mask)),
        island_count=int(n_comp - len(active_labels)),
        island_cell_count=int(n_copper - int(np.count_nonzero(active_mask))),
        via_currents=[],
        hotspots=hotspots_f,
        solver_used=solver_used,
        residual_norm=res_norm,
        reference_voltage_v=coarse_result.reference_voltage_v,
        conductance_scale=mesh.conductance_scale,
    )

    return RoiSubmodelResult(
        roi_index=roi_index,
        roi_box=snapped_box,
        dx_fine_mm=dfx,
        dy_fine_mm=dfy,
        coarse_peak_j_a_per_mm2=coarse_peak_j,
        fine_peak_j_a_per_mm2=fine_peak_j,
        coarse_roi_drop_mv=coarse_roi_drop_mv,
        fine_roi_drop_mv=fine_roi_drop_mv,
        delta_v_correction_mv=delta_v_corr_mv,
        fine_joule_power_w=fine_joule_w,
        coarse_joule_power_w=coarse_roi_joule,
        bc_mode=bc_mode if has_outflow_faces else "dirichlet",
        fine_result=fine_result,
        hotspots=hotspots_f,
    )


def _attach_3d_fem_postpass(
    *,
    board: BoardGeometry,
    net: str,
    ref_result: DcIr25DResult,
    roi_refinement: RoiRefinedIrResult,
    resolved_sources: Sequence[TerminalSpec],
    resolved_sinks: Sequence[TerminalSpec],
    temp_c: float | np.ndarray = 25.0,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    dx_fine_mm: float | None = None,
    dy_fine_mm: float | None = None,
    roi_3d_config: Roi3DConfig | None = None,
) -> None:
    """Run 3D volumetric FEM post-pass on existing ROI windows using *ref_result* as boundary reference."""
    if not roi_refinement.rois:
        return
    from eprjphys.solvers.dc_fem_3d import solve_dc_fem_3d_roi as _solve_3d_roi

    cfg_3d = roi_3d_config or Roi3DConfig(
        dx_mm=dx_fine_mm,
        dy_mm=dy_fine_mm,
        bc_mode="flux_matched",
    )
    for sub in roi_refinement.rois:
        fem_3d = _solve_3d_roi(
            board=board,
            net=net,
            coarse_result=ref_result,
            roi_box=sub.roi_box,
            resolved_sources=resolved_sources,
            resolved_sinks=resolved_sinks,
            temp_c=temp_c,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            config=cfg_3d,
            bc_mode=cfg_3d.bc_mode,
        )
        if fem_3d is not None:
            sub.fem_3d_result = fem_3d
            sub.fine_peak_j_a_per_mm2 = max(
                sub.fine_peak_j_a_per_mm2, fem_3d.peak_current_density_3d_a_per_mm2
            )
            roi_refinement.refined_peak_j_a_per_mm2 = max(
                roi_refinement.refined_peak_j_a_per_mm2,
                fem_3d.peak_current_density_3d_a_per_mm2,
            )


def solve_roi_refined_ir(
    board: BoardGeometry,
    net: str,
    coarse_result: DcIr25DResult | None = None,
    *,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    dx_coarse_mm: float = 0.5,
    dy_coarse_mm: float = 0.5,
    dx_fine_mm: float | None = None,
    dy_fine_mm: float | None = None,
    rois: Sequence[RoiBox | tuple[float, float, float, float]] | None = None,
    max_rois: int = 3,
    roi_half_size_mm: float | None = None,
    temp_c: float | np.ndarray = 25.0,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = True,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
    bc_mode: RoiBcMode = "flux_matched",
    contact_calibration: ContactCalibration | None = None,
    use_3d_fem: bool = False,
    roi_3d_config: Roi3DConfig | None = None,
) -> RoiRefinedIrResult:
    """Run 2-level coarse + fine hotspot ROI submodel 2.5D DC IR-Drop analysis."""
    if bc_mode == "schur":
        # A voltage image cannot supply the missing interface algebra. Rebind the
        # original copper and terminals, retaining an explicitly supplied lattice.
        bounds = None
        if coarse_result is not None:
            dx_coarse_mm, dy_coarse_mm = coarse_result.dx_mm, coarse_result.dy_mm
            bounds = _grid_bounds(coarse_result)
        model = CachedDCIRModel.from_board(
            board, net, sources, sinks, source_refs=source_refs, sink_refs=sink_refs,
            v_source=v_source, total_current_a=total_current_a,
            sink_currents=sink_currents, sink_weights=sink_weights,
            dx_mm=dx_coarse_mm, dy_mm=dy_coarse_mm, bounds_mm=bounds,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots, max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen, solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        halo = max(0, math.ceil((roi_half_size_mm or 0.)/min(model.dx_mm, model.dy_mm)-0.5))
        cfg = CoupledRoiConfig.from_spacing(
            model.dx_mm, model.dy_mm, dx_fine_mm, dy_fine_mm, max_rois=max_rois,
            rois=None if rois is None else tuple(rois), halo_cells=halo,
        )
        coupled_res = model.solve_with_temperature(
            temp_c, coupled_roi=cfg, contact_calibration=contact_calibration
        )
        refinement = coupled_res.roi_refinement
        if (use_3d_fem or roi_3d_config is not None) and refinement is not None and refinement.rois:
            layer_names = tuple(layer.name for layer in board.copper_layers())
            resolved_sources, resolved_sinks, _ = resolve_board_terminals(
                board,
                net,
                sources=sources,
                sinks=sinks,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=v_source,
                total_current_a=total_current_a,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                layer_names=layer_names,
            )
            _attach_3d_fem_postpass(
                board=board,
                net=net,
                ref_result=coupled_res,
                roi_refinement=refinement,
                resolved_sources=resolved_sources,
                resolved_sinks=resolved_sinks,
                temp_c=temp_c,
                subtract_foreign_via_antipads=subtract_foreign_via_antipads,
                antipad_clearance_mm=antipad_clearance_mm,
                default_board_thickness_mm=default_board_thickness_mm,
                dx_fine_mm=dx_fine_mm,
                dy_fine_mm=dy_fine_mm,
                roi_3d_config=roi_3d_config,
            )
        return refinement
    if contact_calibration:
        raise ValueError("Calibrated ROI requires bc_mode='schur'.")
    if bc_mode not in {"flux_matched", "dirichlet"}:
        raise ValueError(f"Unsupported bc_mode: {bc_mode!r}")

    layer_names = tuple(layer.name for layer in board.copper_layers())
    resolved_sources, resolved_sinks, _ = resolve_board_terminals(
        board,
        net,
        sources=sources,
        sinks=sinks,
        source_refs=source_refs,
        sink_refs=sink_refs,
        v_source=v_source,
        total_current_a=total_current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        layer_names=layer_names,
    )

    if coarse_result is None:
        coarse_model = CachedDCIRModel.from_board(
            board,
            net,
            sources=resolved_sources,
            sinks=resolved_sinks,
            dx_mm=dx_coarse_mm,
            dy_mm=dy_coarse_mm,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        coarse_result = coarse_model.solve_with_temperature(temp_c=temp_c)

    if rois is not None:
        roi_boxes = [
            r
            if isinstance(r, RoiBox)
            else RoiBox(float(r[0]), float(r[1]), float(r[2]), float(r[3]), reason="explicit")
            for r in rois
        ]
    else:
        roi_boxes = select_hotspot_rois(
            board,
            net,
            coarse_result,
            max_rois=max_rois,
            roi_half_size_mm=roi_half_size_mm,
        )

    run_3d = bool(use_3d_fem or roi_3d_config is not None)
    cfg_3d: Roi3DConfig | None = None
    solve_dc_fem_3d_roi = None
    if run_3d:
        from eprjphys.solvers.dc_fem_3d import solve_dc_fem_3d_roi as _solve_3d_roi

        solve_dc_fem_3d_roi = _solve_3d_roi
        cfg_3d = roi_3d_config or Roi3DConfig(
            dx_mm=dx_fine_mm,
            dy_mm=dy_fine_mm,
            bc_mode=bc_mode,  # type: ignore[arg-type]
        )

    sub_results: list[RoiSubmodelResult] = []
    for idx, rb in enumerate(roi_boxes):
        sub = _solve_single_roi(
            max_grid_cells=max_grid_cells,
            board=board,
            net=net,
            coarse_result=coarse_result,
            roi_index=idx + 1,
            roi_box=rb,
            resolved_sources=resolved_sources,
            resolved_sinks=resolved_sinks,
            dx_fine_mm=dx_fine_mm,
            dy_fine_mm=dy_fine_mm,
            temp_c=temp_c,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            solver=solver,
            bc_mode=bc_mode,
        )
        if sub is not None:
            if run_3d and solve_dc_fem_3d_roi is not None and cfg_3d is not None:
                fem_3d = solve_dc_fem_3d_roi(
                    board=board,
                    net=net,
                    coarse_result=coarse_result,
                    roi_box=sub.roi_box,
                    resolved_sources=resolved_sources,
                    resolved_sinks=resolved_sinks,
                    temp_c=temp_c,
                    subtract_foreign_via_antipads=subtract_foreign_via_antipads,
                    antipad_clearance_mm=antipad_clearance_mm,
                    default_board_thickness_mm=default_board_thickness_mm,
                    config=cfg_3d,
                    bc_mode=bc_mode,  # type: ignore[arg-type]
                )
                if fem_3d is not None:
                    sub.fem_3d_result = fem_3d
                    sub.fine_peak_j_a_per_mm2 = max(
                        sub.fine_peak_j_a_per_mm2, fem_3d.peak_current_density_3d_a_per_mm2
                    )
                    sub.fine_roi_drop_mv = fem_3d.max_voltage_drop_v * 1.0e3
                    sub.delta_v_correction_mv = sub.fine_roi_drop_mv - sub.coarse_roi_drop_mv
                    sub.fine_joule_power_w = fem_3d.joule_power_w
            sub_results.append(sub)

    coarse_max_drop_mv = coarse_result.max_ir_drop_v * 1.0e3
    # The local Dirichlet boundaries are anchored to the same coarse solution.
    # Independent window corrections are not series drops: take the envelope
    # of retained coarse and replaced fine potentials in that common reference.
    polarity = -1.0 if coarse_result.reference_voltage_v < 0 else 1.0
    def max_drop_mv(values):
        valid = values[np.isfinite(values)]
        return float(np.max(polarity * (coarse_result.reference_voltage_v - valid), initial=0.) * 1e3)

    # Combine fine ROI peak J with coarse cells outside all ROIs.
    outside_mask = coarse_result.active_mask.copy()
    xs_c = coarse_result.x_coords_mm
    ys_c = coarse_result.y_coords_mm
    for r in sub_results:
        in_x = (xs_c >= r.roi_box.xmin_mm) & (xs_c <= r.roi_box.xmax_mm)
        in_y = (ys_c >= r.roi_box.ymin_mm) & (ys_c <= r.roi_box.ymax_mm)
        outside_mask[:, np.ix_(in_y, in_x)[0], np.ix_(in_y, in_x)[1]] = False

    refined_max_drop_mv = max(
        [max_drop_mv(coarse_result.voltage_v[outside_mask])]
        + [
            max_drop_mv(
                r.fem_3d_result.node_voltage_v
                if r.fem_3d_result is not None
                else r.fine_result.voltage_v[r.fine_result.active_mask]
            )
            for r in sub_results
        ]
    ) if sub_results else coarse_max_drop_mv
    total_dv_corr_mv = refined_max_drop_mv - coarse_max_drop_mv
    coarse_out_j = (
        float(np.nanmax(coarse_result.current_density_a_per_mm2[outside_mask]))
        if np.any(outside_mask & np.isfinite(coarse_result.current_density_a_per_mm2))
        else 0.0
    )
    fine_peak_j = max((r.fine_peak_j_a_per_mm2 for r in sub_results), default=0.0)
    refined_peak_j = (
        max(coarse_out_j, fine_peak_j)
        if sub_results
        else coarse_result.peak_current_density_a_per_mm2
    )
    eff_dx_fine = min(
        (r.dx_fine_mm for r in sub_results),
        default=dx_fine_mm or coarse_result.dx_mm,
    )

    return RoiRefinedIrResult(
        coarse_result=coarse_result,
        rois=sub_results,
        unresolved_indices=tuple(
            i
            for i in range(1, len(roi_boxes) + 1)
            if i not in {result.roi_index for result in sub_results}
        ),
        coarse_max_ir_drop_mv=coarse_max_drop_mv,
        refined_max_ir_drop_mv=refined_max_drop_mv,
        total_delta_v_correction_mv=total_dv_corr_mv,
        coarse_peak_j_a_per_mm2=coarse_result.peak_current_density_a_per_mm2,
        refined_peak_j_a_per_mm2=refined_peak_j,
        dx_coarse_mm=coarse_result.dx_mm,
        dx_fine_mm=eff_dx_fine,
    )
