"""Local 3D volumetric DC conduction FEM solver using scikit-fem (MeshHex / ElementHex1).

Solves the steady-state 3D Laplace/conduction PDE:

    div(sigma(x, y, z, T) * grad(phi)) = 0

on extruded copper layers, plated via barrels (annular walls of thickness `plating_m`),
and conductive via fills (`fill_sigma_s_per_m`). Designed for local ROI submodels coupled
to the 2.5D DC IR-Drop solver as well as standalone 3D thick-copper and via verification.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import shapely
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_types import (
    DcBalance,
    DcFem3DResult,
    DcIr25DResult,
    Roi3DBcMode,
    Roi3DConfig,
    RoiBox,
    TerminalSpec,
)
from eprjphys.solvers.mesh_25d import build_board_layer_specs
from eprjphys.solvers.mesh_geometry import (
    LayerCopperSpec,
    ViaSpec,
    coerce_layer_spec,
    coerce_via_spec,
    extract_polygonal,
    resolve_layer_z_mm,
    to_polygon_geom,
    trace_to_polygon,
)

PadSurface = Literal["outer", "top", "bottom", "both", "full_thickness"]


def _import_skfem() -> tuple[Any, ...]:
    """Lazily import scikit-fem components, raising a clear error if the fem extra is absent."""
    try:
        import skfem
        from skfem import Basis, BilinearForm, DiscreteField, ElementHex1, MeshHex, asm
        from skfem.helpers import dot, grad
    except ImportError as exc:
        raise ImportError(
            "3D volumetric DC FEM requires the optional 'fem' dependency (scikit-fem>=10.0.0). "
            'Install it with: pip install "eprjphys[fem]" (or `uv sync --extra fem`).'
        ) from exc
    return skfem, Basis, BilinearForm, DiscreteField, ElementHex1, MeshHex, asm, dot, grad


@dataclass(slots=True)
class _ZSliceInfo:
    kind: Literal["copper", "via_gap"]
    layer_idx: int  # For copper: layer index. For via_gap: upper layer index (l between l and l+1).
    z_lo_mm: float
    z_hi_mm: float


@dataclass(slots=True)
class _HexMesh3D:
    mesh: Any
    x_nodes_mm: np.ndarray
    y_nodes_mm: np.ndarray
    z_nodes_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    slices: list[_ZSliceInfo]
    layer_z_bounds_mm: list[tuple[float, float]]
    layer_z_node_ranges: list[tuple[int, int]]  # inclusive (k_lo, k_hi) in z_nodes_mm
    # Mapping from active element index e -> (k_slice, r, c)
    elem_krc: np.ndarray
    elem_is_via: np.ndarray
    # For each active element e: (f_cu, f_fill, fill_sigma_20c, layer_idx_or_upper)
    elem_f_cu: np.ndarray
    elem_f_fill: np.ndarray
    elem_fill_sigma: np.ndarray
    elem_layer_a: np.ndarray
    elem_layer_b: np.ndarray
    # Mapping from tensor grid vertex (k, r, c) -> compact vertex id (-1 if unused)
    grid_to_dof: np.ndarray  # shape (nz+1, ny+1, nx+1)
    # Compact vertex coordinates in mm: shape (3, n_dofs)
    node_coords_mm: np.ndarray
    # Active 3D mask (nz, ny, nx) -> element index (-1 if inactive)
    elem_grid_id: np.ndarray


def _build_layer_copper_geoms(
    layer_specs: Sequence[LayerCopperSpec],
    clip_box: Polygon,
) -> list[Any]:
    """Build clipped 2D Shapely copper polygons for each layer."""
    geoms: list[Any] = []
    for spec in layer_specs:
        parts: list[Any] = []
        for poly in spec.polygons:
            g = to_polygon_geom(poly)
            if not g.is_empty and g.intersects(clip_box):
                clipped = extract_polygonal(g.intersection(clip_box))
                if not clipped.is_empty:
                    parts.append(clipped)
        for tr in spec.traces:
            g = trace_to_polygon(tr)
            if not g.is_empty and g.intersects(clip_box):
                clipped = extract_polygonal(g.intersection(clip_box))
                if not clipped.is_empty:
                    parts.append(clipped)
        if not parts:
            geoms.append(Polygon())
            continue
        merged = extract_polygonal(unary_union(parts))
        if spec.antipads and not merged.is_empty:
            anti_parts = []
            for ap in spec.antipads:
                ag = to_polygon_geom(ap)
                if not ag.is_empty and ag.intersects(clip_box):
                    anti_parts.append(ag)
            if anti_parts:
                merged = extract_polygonal(merged.difference(unary_union(anti_parts)))
        geoms.append(merged)
    return geoms


def _build_z_slices(
    layer_specs: Sequence[LayerCopperSpec],
    layer_z_mm: tuple[float, ...],
    vias: Sequence[ViaSpec],
    layer_index: dict[str, int],
    nz_copper: int,
    nz_via: int,
) -> tuple[np.ndarray, list[_ZSliceInfo], list[tuple[float, float]], list[tuple[int, int]]]:
    """Build conformal z-node coordinates spanning copper layers and via-traversed dielectric gaps."""
    n_layers = len(layer_specs)
    # Determine raw z bounds for each copper layer.
    z_bounds: list[tuple[float, float]] = []
    for i, spec in enumerate(layer_specs):
        t_mm = max(float(spec.thickness_m) * 1.0e3, 1.0e-6)
        zc = float(layer_z_mm[i])
        z_bounds.append((zc - 0.5 * t_mm, zc + 0.5 * t_mm))

    # Ensure strictly non-overlapping z intervals in ascending order.
    for i in range(n_layers - 1):
        if z_bounds[i][1] >= z_bounds[i + 1][0]:
            mid = 0.5 * (z_bounds[i][1] + z_bounds[i + 1][0])
            eps = 1.0e-5
            z_bounds[i] = (z_bounds[i][0], mid - eps)
            z_bounds[i + 1] = (mid + eps, max(z_bounds[i + 1][1], mid + 2.0 * eps))

    # Determine which inter-layer dielectric gaps are traversed by at least one via.
    gap_has_via = [False] * max(0, n_layers - 1)
    for v in vias:
        if v.start_layer in layer_index and v.end_layer in layer_index:
            lo = min(layer_index[v.start_layer], layer_index[v.end_layer])
            hi = max(layer_index[v.start_layer], layer_index[v.end_layer])
            for g_i in range(lo, hi):
                gap_has_via[g_i] = True

    z_nodes_list: list[float] = []
    slices: list[_ZSliceInfo] = []
    layer_z_node_ranges: list[tuple[int, int]] = []

    for i in range(n_layers):
        z_lo, z_hi = z_bounds[i]
        seg_nodes = np.linspace(z_lo, z_hi, nz_copper + 1)
        if not z_nodes_list:
            k_start = 0
            z_nodes_list.extend(float(z) for z in seg_nodes)
        else:
            if abs(seg_nodes[0] - z_nodes_list[-1]) <= 1.0e-9:
                k_start = len(z_nodes_list) - 1
                z_nodes_list.extend(float(z) for z in seg_nodes[1:])
            else:
                # Non-adjacent copper layer with no via crossing the preceding gap:
                # insert a single inactive dielectric spacer slice to keep MeshHex valid.
                slices.append(
                    _ZSliceInfo(
                        kind="via_gap",
                        layer_idx=i - 1,
                        z_lo_mm=z_nodes_list[-1],
                        z_hi_mm=float(seg_nodes[0]),
                    )
                )
                k_start = len(z_nodes_list)
                z_nodes_list.extend(float(z) for z in seg_nodes)
        k_end = len(z_nodes_list) - 1
        layer_z_node_ranges.append((k_start, k_end))
        for k_s in range(nz_copper):
            slices.append(
                _ZSliceInfo(
                    kind="copper",
                    layer_idx=i,
                    z_lo_mm=float(seg_nodes[k_s]),
                    z_hi_mm=float(seg_nodes[k_s + 1]),
                )
            )
        if i < n_layers - 1 and gap_has_via[i]:
            g_lo = z_bounds[i][1]
            g_hi = z_bounds[i + 1][0]
            g_nodes = np.linspace(g_lo, g_hi, nz_via + 1)
            z_nodes_list.extend(float(z) for z in g_nodes[1:])
            for k_g in range(nz_via):
                slices.append(
                    _ZSliceInfo(
                        kind="via_gap",
                        layer_idx=i,
                        z_lo_mm=float(g_nodes[k_g]),
                        z_hi_mm=float(g_nodes[k_g + 1]),
                    )
                )

    return np.asarray(z_nodes_list, dtype=np.float64), slices, z_bounds, layer_z_node_ranges


def _choose_3d_xy_counts(
    width_mm: float,
    height_mm: float,
    dx_mm: float,
    dy_mm: float,
    nz_nodes: int,
    max_dofs_3d: int,
    strict_dof_limit: bool,
) -> tuple[int, int, float, float]:
    """Compute (nx, ny, dx, dy) aligned to ROI bounds while respecting max_dofs_3d."""
    nx = max(1, int(math.ceil(width_mm / dx_mm - 1.0e-9)))
    ny = max(1, int(math.ceil(height_mm / dy_mm - 1.0e-9)))
    est_dofs = (nx + 1) * (ny + 1) * nz_nodes
    if est_dofs > max_dofs_3d:
        if strict_dof_limit:
            raise ValueError(
                f"3D FEM mesh estimated DOFs ({est_dofs}) exceeds max_dofs_3d={max_dofs_3d}. "
                "Increase dx_mm/dy_mm, reduce nz_copper/nz_via, or raise max_dofs_3d."
            )
        max_xy_nodes = max(4, max_dofs_3d // max(nz_nodes, 2))
        if max_xy_nodes < 4:
            raise ValueError(
                f"max_dofs_3d={max_dofs_3d} is too small for nz_nodes={nz_nodes} "
                f"(minimum 4 * {nz_nodes} = {4 * nz_nodes} DOFs required)."
            )
        scale = math.sqrt(((nx + 1) * (ny + 1)) / float(max_xy_nodes)) * 1.02
        nx = max(1, int(math.floor(nx / scale)))
        ny = max(1, int(math.floor(ny / scale)))
        while (nx + 1) * (ny + 1) * nz_nodes > max_dofs_3d and (nx > 1 or ny > 1):
            if nx >= ny and nx > 1:
                nx -= 1
            elif ny > 1:
                ny -= 1
            else:
                break
        if (nx + 1) * (ny + 1) * nz_nodes > max_dofs_3d:
            raise ValueError(
                f"Minimal 3D mesh DOFs ({(nx + 1) * (ny + 1) * nz_nodes}) exceeds "
                f"max_dofs_3d={max_dofs_3d}."
            )
    eff_dx = width_mm / float(nx)
    eff_dy = height_mm / float(ny)
    return nx, ny, eff_dx, eff_dy


def _build_3d_hex_mesh(
    layer_specs: Sequence[LayerCopperSpec],
    layer_z_mm: tuple[float, ...],
    vias: Sequence[ViaSpec],
    roi_box: RoiBox,
    dx_mm: float,
    dy_mm: float,
    nz_copper: int,
    nz_via: int,
    max_dofs_3d: int,
    strict_dof_limit: bool,
) -> _HexMesh3D:
    """Build conformal active 3D hexahedral mesh for extruded copper layers and 3D vias."""
    _, _, _, _, _, mesh_hex_cls, _, _, _ = _import_skfem()

    layer_index = {spec.name: i for i, spec in enumerate(layer_specs)}
    n_layers = len(layer_specs)
    clip_poly = box(roi_box.xmin_mm, roi_box.ymin_mm, roi_box.xmax_mm, roi_box.ymax_mm)
    copper_geoms = _build_layer_copper_geoms(layer_specs, clip_poly)

    # Filter vias that intersect the ROI and have valid start/end layers.
    roi_vias: list[ViaSpec] = []
    for v in vias:
        if v.start_layer not in layer_index or v.end_layer not in layer_index:
            continue
        r_check = max(0.5 * v.drill_mm, 0.5 * v.pad_mm, 0.05)
        if (
            v.x_mm + r_check >= roi_box.xmin_mm
            and v.x_mm - r_check <= roi_box.xmax_mm
            and v.y_mm + r_check >= roi_box.ymin_mm
            and v.y_mm - r_check <= roi_box.ymax_mm
        ):
            roi_vias.append(v)

    z_nodes_mm, slices, z_bounds, layer_z_node_ranges = _build_z_slices(
        layer_specs, layer_z_mm, roi_vias, layer_index, nz_copper, nz_via
    )
    nz = len(slices)
    nx, ny, eff_dx, eff_dy = _choose_3d_xy_counts(
        roi_box.width_mm,
        roi_box.height_mm,
        dx_mm,
        dy_mm,
        nz + 1,
        max_dofs_3d,
        strict_dof_limit,
    )

    x_nodes_mm = np.linspace(roi_box.xmin_mm, roi_box.xmax_mm, nx + 1)
    y_nodes_mm = np.linspace(roi_box.ymin_mm, roi_box.ymax_mm, ny + 1)
    xc_mm = 0.5 * (x_nodes_mm[:-1] + x_nodes_mm[1:])
    yc_mm = 0.5 * (y_nodes_mm[:-1] + y_nodes_mm[1:])
    xx_c, yy_c = np.meshgrid(xc_mm, yc_mm)  # shape (ny, nx)

    # 1. Rasterize copper layers on (ny, nx).
    cu_frac = np.zeros((n_layers, ny, nx), dtype=np.float64)
    for l_i, geom in enumerate(copper_geoms):
        if geom.is_empty:
            continue
        hit = shapely.contains_xy(geom, xx_c.ravel(), yy_c.ravel()).reshape(ny, nx)
        if not np.any(hit):
            # Fallback for very thin features narrower than cell spacing: check cell-box intersection.
            for r in range(ny):
                for c in range(nx):
                    cb = box(x_nodes_mm[c], y_nodes_mm[r], x_nodes_mm[c + 1], y_nodes_mm[r + 1])
                    if geom.intersects(cb):
                        hit[r, c] = True
        cu_frac[l_i, hit] = 1.0

    # 2. Rasterize plated via barrels and conductive via fills with exact area fractions.
    n_gaps = max(0, n_layers - 1)
    gap_cu_frac = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    gap_fill_frac = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    gap_fill_sigma = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    cu_fill_frac = np.zeros((n_layers, ny, nx), dtype=np.float64)
    cu_fill_sigma = np.zeros((n_layers, ny, nx), dtype=np.float64)
    cell_area = eff_dx * eff_dy

    for v in roi_vias:
        lo = min(layer_index[v.start_layer], layer_index[v.end_layer])
        hi = max(layer_index[v.start_layer], layer_index[v.end_layer])
        r_outer = max(0.5 * v.drill_mm, 1.0e-4)
        plating_mm = max(float(v.plating_m) * 1.0e3, 0.0)
        r_inner = max(0.0, r_outer - plating_mm)
        has_fill = float(v.fill_sigma_s_per_m) > 0.0

        c0 = max(0, int(math.floor((v.x_mm - r_outer - roi_box.xmin_mm) / eff_dx)))
        c1 = min(nx, int(math.ceil((v.x_mm + r_outer - roi_box.xmin_mm) / eff_dx)))
        r0 = max(0, int(math.floor((v.y_mm - r_outer - roi_box.ymin_mm) / eff_dy)))
        r1 = min(ny, int(math.ceil((v.y_mm + r_outer - roi_box.ymin_mm) / eff_dy)))
        if c0 >= c1 or r0 >= r1:
            continue

        center = Point(v.x_mm, v.y_mm)
        outer_disk = center.buffer(r_outer, quad_segs=24)
        inner_disk = center.buffer(r_inner, quad_segs=24) if r_inner > 1.0e-9 else Polygon()
        barrel_ring = outer_disk.difference(inner_disk) if not inner_disk.is_empty else outer_disk

        for r in range(r0, r1):
            for c in range(c0, c1):
                cb = box(x_nodes_mm[c], y_nodes_mm[r], x_nodes_mm[c + 1], y_nodes_mm[r + 1])
                f_barrel = cb.intersection(barrel_ring).area / cell_area
                f_inner = (cb.intersection(inner_disk).area / cell_area) if not inner_disk.is_empty else 0.0
                if f_barrel <= 1.0e-9 and f_inner <= 1.0e-9:
                    continue

                # Dielectric gaps spanned by this via.
                for g_i in range(lo, hi):
                    if f_barrel > 1.0e-9:
                        gap_cu_frac[g_i, r, c] = min(1.0, gap_cu_frac[g_i, r, c] + f_barrel)
                    if has_fill and f_inner > 1.0e-9:
                        new_f = min(1.0 - gap_cu_frac[g_i, r, c], gap_fill_frac[g_i, r, c] + f_inner)
                        if new_f > 0.0:
                            gap_fill_frac[g_i, r, c] = new_f
                            gap_fill_sigma[g_i, r, c] = float(v.fill_sigma_s_per_m)

                # Copper layers spanned by this via: cut hollow drill bore or apply fill conductivity.
                for l_i in range(lo, hi + 1):
                    if f_inner > 1.0e-9:
                        if has_fill:
                            # Replace inner bore copper with fill material conductivity.
                            cu_rem = max(0.0, cu_frac[l_i, r, c] - f_inner)
                            cu_frac[l_i, r, c] = min(1.0, cu_rem + f_barrel) if cu_rem > 0 else f_barrel
                            cu_fill_frac[l_i, r, c] = min(1.0 - cu_frac[l_i, r, c], f_inner)
                            cu_fill_sigma[l_i, r, c] = float(v.fill_sigma_s_per_m)
                        else:
                            # Hollow plated via: subtract unplated inner bore from copper sheet.
                            cu_frac[l_i, r, c] = max(0.0, cu_frac[l_i, r, c] - f_inner)
                            if cu_frac[l_i, r, c] < 1.0e-4:
                                cu_frac[l_i, r, c] = 0.0

    # 3. Assemble active element lists across (nz, ny, nx).
    active_3d = np.zeros((nz, ny, nx), dtype=bool)
    f_cu_3d = np.zeros((nz, ny, nx), dtype=np.float64)
    f_fill_3d = np.zeros((nz, ny, nx), dtype=np.float64)
    fill_sig_3d = np.zeros((nz, ny, nx), dtype=np.float64)
    is_via_3d = np.zeros((nz, ny, nx), dtype=bool)
    layer_a_3d = np.zeros((nz, ny, nx), dtype=np.int32)
    layer_b_3d = np.zeros((nz, ny, nx), dtype=np.int32)

    for k, sl in enumerate(slices):
        if sl.kind == "copper":
            l_i = sl.layer_idx
            fc = cu_frac[l_i]
            ff = cu_fill_frac[l_i]
            act = (fc + ff) > 1.0e-6
            active_3d[k] = act
            f_cu_3d[k] = fc
            f_fill_3d[k] = ff
            fill_sig_3d[k] = cu_fill_sigma[l_i]
            layer_a_3d[k] = l_i
            layer_b_3d[k] = l_i
        else:
            g_i = sl.layer_idx
            if g_i < n_gaps:
                fc = gap_cu_frac[g_i]
                ff = gap_fill_frac[g_i]
                act = (fc + ff) > 1.0e-6
                active_3d[k] = act
                f_cu_3d[k] = fc
                f_fill_3d[k] = ff
                fill_sig_3d[k] = gap_fill_sigma[g_i]
                is_via_3d[k] = act
                layer_a_3d[k] = g_i
                layer_b_3d[k] = min(g_i + 1, n_layers - 1)

    if not np.any(active_3d):
        raise ValueError("No active conductive 3D elements found inside ROI.")

    # Build full tensor MeshHex in meters and filter to active elements.
    # MeshHex.init_tensor(x, y, z) orders elements with x fastest? Let's map via element centers
    # or explicit index mapping so ordering is guaranteed independent of skfem internal layout.
    x_m = x_nodes_mm * 1.0e-3
    y_m = y_nodes_mm * 1.0e-3
    z_m = z_nodes_mm * 1.0e-3
    full_mesh = mesh_hex_cls().init_tensor(x_m, y_m, z_m)

    # Map each tensor element to (k, r, c) using its centroid (exact and order-independent).
    ec_mm = full_mesh.p[:, full_mesh.t].mean(axis=1) * 1.0e3  # shape (3, n_full_elems)
    e_c = np.clip(np.searchsorted(x_nodes_mm, ec_mm[0], side="right") - 1, 0, nx - 1)
    e_r = np.clip(np.searchsorted(y_nodes_mm, ec_mm[1], side="right") - 1, 0, ny - 1)
    e_k = np.clip(np.searchsorted(z_nodes_mm, ec_mm[2], side="right") - 1, 0, nz - 1)

    keep = active_3d[e_k, e_r, e_c]
    t_keep = full_mesh.t[:, keep]
    used_verts, inv = np.unique(t_keep, return_inverse=True)
    n_dofs = int(len(used_verts))
    if n_dofs > max_dofs_3d:
        raise ValueError(
            f"Constructed 3D mesh has {n_dofs} DOFs which exceeds max_dofs_3d={max_dofs_3d}."
        )

    p_sub = np.ascontiguousarray(full_mesh.p[:, used_verts], dtype=np.float64)
    t_sub = np.ascontiguousarray(inv.reshape(8, -1), dtype=np.int64)
    mesh = mesh_hex_cls(p_sub, t_sub)

    # Build grid_to_dof lookup table (nz+1, ny+1, nx+1) -> compact vertex id.
    node_coords_mm = p_sub * 1.0e3
    grid_to_dof = np.full((nz + 1, ny + 1, nx + 1), -1, dtype=np.int64)
    v_c = np.clip(np.rint((node_coords_mm[0] - roi_box.xmin_mm) / eff_dx).astype(np.int64), 0, nx)
    v_r = np.clip(np.rint((node_coords_mm[1] - roi_box.ymin_mm) / eff_dy).astype(np.int64), 0, ny)
    # z_nodes_mm is non-uniform; use searchsorted with nearest-node snap.
    v_k = np.clip(np.searchsorted(z_nodes_mm, node_coords_mm[2]), 0, nz)
    prev_k = np.maximum(v_k - 1, 0)
    use_prev = np.abs(z_nodes_mm[prev_k] - node_coords_mm[2]) < np.abs(
        z_nodes_mm[v_k] - node_coords_mm[2]
    )
    v_k = np.where(use_prev, prev_k, v_k)
    grid_to_dof[v_k, v_r, v_c] = np.arange(n_dofs, dtype=np.int64)

    kept_k = e_k[keep]
    kept_r = e_r[keep]
    kept_c = e_c[keep]
    elem_krc = np.column_stack([kept_k, kept_r, kept_c]).astype(np.int64)
    elem_grid_id = np.full((nz, ny, nx), -1, dtype=np.int64)
    elem_grid_id[kept_k, kept_r, kept_c] = np.arange(len(kept_k), dtype=np.int64)

    return _HexMesh3D(
        mesh=mesh,
        x_nodes_mm=x_nodes_mm,
        y_nodes_mm=y_nodes_mm,
        z_nodes_mm=z_nodes_mm,
        dx_mm=eff_dx,
        dy_mm=eff_dy,
        slices=slices,
        layer_z_bounds_mm=z_bounds,
        layer_z_node_ranges=layer_z_node_ranges,
        elem_krc=elem_krc,
        elem_is_via=is_via_3d[kept_k, kept_r, kept_c],
        elem_f_cu=f_cu_3d[kept_k, kept_r, kept_c],
        elem_f_fill=f_fill_3d[kept_k, kept_r, kept_c],
        elem_fill_sigma=fill_sig_3d[kept_k, kept_r, kept_c],
        elem_layer_a=layer_a_3d[kept_k, kept_r, kept_c],
        elem_layer_b=layer_b_3d[kept_k, kept_r, kept_c],
        grid_to_dof=grid_to_dof,
        node_coords_mm=node_coords_mm,
        elem_grid_id=elem_grid_id,
    )


def _evaluate_element_conductivities(
    hex_mesh: _HexMesh3D,
    layer_specs: Sequence[LayerCopperSpec],
    temp_c: float | np.ndarray,
    coarse_result: DcIr25DResult | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute temperature-dependent (sigma_e, sigma_j) [S/m] per 3D element.

    sigma_e is the volume-averaged effective conductivity used for stiffness assembly
    and Joule power conservation. sigma_j is the local physical conductor conductivity
    used for current-density post-processing so plated via elements report true copper
    barrel |J| independent of XY cell area fraction.
    """
    n_elems = len(hex_mesh.elem_krc)
    rho_20 = copper_resistivity(20.0)
    ec_mm = hex_mesh.mesh.p[:, hex_mesh.mesh.t].mean(axis=1) * 1.0e3  # (3, n_elems)

    if np.ndim(temp_c) == 0:
        t_elem = np.full(n_elems, float(temp_c), dtype=np.float64)
    else:
        temp_arr = np.asarray(temp_c, dtype=np.float64)
        if temp_arr.ndim == 3 and coarse_result is not None:
            xs_c = coarse_result.x_coords_mm
            ys_c = coarse_result.y_coords_mm
            x0_c = float(xs_c[0] - 0.5 * coarse_result.dx_mm)
            y0_c = float(ys_c[0] - 0.5 * coarse_result.dy_mm)
            ny_c, nx_c = temp_arr.shape[1], temp_arr.shape[2]
            c_idx = np.clip(
                np.floor((ec_mm[0] - x0_c) / coarse_result.dx_mm).astype(np.int64), 0, nx_c - 1
            )
            r_idx = np.clip(
                np.floor((ec_mm[1] - y0_c) / coarse_result.dy_mm).astype(np.int64), 0, ny_c - 1
            )
            la = np.clip(hex_mesh.elem_layer_a, 0, temp_arr.shape[0] - 1)
            lb = np.clip(hex_mesh.elem_layer_b, 0, temp_arr.shape[0] - 1)
            t_elem = 0.5 * (temp_arr[la, r_idx, c_idx] + temp_arr[lb, r_idx, c_idx])
        elif temp_arr.ndim == 3:
            # Map linearly over ROI box when no coarse grid is supplied.
            ny_t, nx_t = temp_arr.shape[1], temp_arr.shape[2]
            xmin, xmax = float(hex_mesh.x_nodes_mm[0]), float(hex_mesh.x_nodes_mm[-1])
            ymin, ymax = float(hex_mesh.y_nodes_mm[0]), float(hex_mesh.y_nodes_mm[-1])
            c_idx = np.clip(
                np.floor((ec_mm[0] - xmin) / max(xmax - xmin, 1.0e-12) * nx_t).astype(np.int64),
                0,
                nx_t - 1,
            )
            r_idx = np.clip(
                np.floor((ec_mm[1] - ymin) / max(ymax - ymin, 1.0e-12) * ny_t).astype(np.int64),
                0,
                ny_t - 1,
            )
            la = np.clip(hex_mesh.elem_layer_a, 0, temp_arr.shape[0] - 1)
            lb = np.clip(hex_mesh.elem_layer_b, 0, temp_arr.shape[0] - 1)
            t_elem = 0.5 * (temp_arr[la, r_idx, c_idx] + temp_arr[lb, r_idx, c_idx])
        else:
            raise ValueError(
                f"temp_c must be a scalar or 3D (n_layers, ny, nx) array, got shape {temp_arr.shape}."
            )

    alphas = np.array(
        [
            float(spec.tcr_per_c) if spec.tcr_per_c is not None else CU_ALPHA_20C
            for spec in layer_specs
        ],
        dtype=np.float64,
    )
    alpha_e = 0.5 * (alphas[hex_mesh.elem_layer_a] + alphas[hex_mesh.elem_layer_b])
    denom_cu = np.maximum(1.0 + alpha_e * (t_elem - 20.0), 1.0e-3)
    sigma_cu = 1.0 / (rho_20 * denom_cu)

    denom_fill = np.maximum(1.0 + CU_ALPHA_20C * (t_elem - 20.0), 1.0e-3)
    sigma_fill = hex_mesh.elem_fill_sigma / denom_fill

    sigma_e = np.maximum(
        hex_mesh.elem_f_cu * sigma_cu + hex_mesh.elem_f_fill * sigma_fill,
        1.0e-12,
    )
    sigma_j = sigma_e.copy()
    via_cu_mask = hex_mesh.elem_is_via & (hex_mesh.elem_f_cu > 0.0)
    via_fill_only_mask = (
        hex_mesh.elem_is_via & (hex_mesh.elem_f_cu <= 0.0) & (hex_mesh.elem_f_fill > 0.0)
    )
    sigma_j[via_cu_mask] = sigma_cu[via_cu_mask]
    sigma_j[via_fill_only_mask] = sigma_fill[via_fill_only_mask]
    sigma_j = np.maximum(sigma_j, 1.0e-12)
    return sigma_e, sigma_j


def _target_z_node_indices(
    hex_mesh: _HexMesh3D,
    layer_idx: int,
    n_layers: int,
    pad_surface: PadSurface,
) -> tuple[list[int], int]:
    """Return (z_node_indices, surface_z_slice_idx) for a terminal on copper layer *layer_idx*."""
    k_lo, k_hi = hex_mesh.layer_z_node_ranges[layer_idx]
    if pad_surface == "full_thickness":
        return list(range(k_lo, k_hi + 1)), k_lo
    if pad_surface == "both":
        return ([k_lo, k_hi] if k_hi != k_lo else [k_lo]), k_lo
    if pad_surface == "top":
        return [k_lo], k_lo
    if pad_surface == "bottom":
        return [k_hi], max(k_lo, k_hi - 1)
    # "outer": physical exposed surface of PCB (z_lo for top/inner, z_hi for bottom of multi-layer)
    if n_layers > 1 and layer_idx == n_layers - 1:
        return [k_hi], max(k_lo, k_hi - 1)
    return [k_lo], k_lo


def _apply_surface_dirichlet_terminal(
    hex_mesh: _HexMesh3D,
    term: TerminalSpec,
    layer_idx: int,
    n_layers: int,
    pad_surface: PadSurface,
    dir_mask: np.ndarray,
    dir_val: np.ndarray,
) -> bool:
    """Pin mesh vertices on the target copper surface covered by *term.region*."""
    if term.voltage_v is None:
        return False
    z_ks, _ = _target_z_node_indices(hex_mesh, layer_idx, n_layers, pad_surface)
    geom = to_polygon_geom(term.region)
    if geom.is_empty:
        return False

    hit_dofs: list[int] = []
    # Collect all active DOFs on the target z-plane(s).
    plane_dofs = []
    for kz in z_ks:
        ids = hex_mesh.grid_to_dof[kz].ravel()
        ids = ids[ids >= 0]
        if ids.size > 0:
            plane_dofs.append(ids)
    if not plane_dofs:
        return False
    cand = np.unique(np.concatenate(plane_dofs))
    xy = hex_mesh.node_coords_mm[:2, cand]
    # Include nodes inside or on boundary of terminal polygon (within small tolerance).
    inside = shapely.covers(geom.buffer(1.0e-7), shapely.points(xy[0], xy[1]))
    if np.any(inside):
        hit_dofs.extend(int(d) for d in cand[inside])
    else:
        # Check if terminal actually overlaps this ROI before falling back to nearest node.
        roi_poly = box(
            float(hex_mesh.x_nodes_mm[0]),
            float(hex_mesh.y_nodes_mm[0]),
            float(hex_mesh.x_nodes_mm[-1]),
            float(hex_mesh.y_nodes_mm[-1]),
        )
        if geom.intersects(roi_poly):
            c_pt = geom.centroid
            dist2 = (xy[0] - c_pt.x) ** 2 + (xy[1] - c_pt.y) ** 2
            best = int(np.argmin(dist2))
            if dist2[best] <= (max(hex_mesh.dx_mm, hex_mesh.dy_mm) * 1.5) ** 2:
                hit_dofs.append(int(cand[best]))

    if not hit_dofs:
        return False
    idx = np.asarray(hit_dofs, dtype=np.int64)
    dir_mask[idx] = True
    dir_val[idx] = float(term.voltage_v)
    return True


def _apply_surface_neumann_terminal(
    hex_mesh: _HexMesh3D,
    term: TerminalSpec,
    layer_idx: int,
    n_layers: int,
    pad_surface: PadSurface,
    current_a: float,
    dir_mask: np.ndarray,
    nodal_rhs: np.ndarray,
) -> float:
    """Inject consistent ElementHex1 surface current (-current_a for sink) over *term.region*."""
    if abs(current_a) <= 0.0:
        return 0.0
    z_ks, k_slice = _target_z_node_indices(hex_mesh, layer_idx, n_layers, pad_surface)
    geom = to_polygon_geom(term.region)
    if geom.is_empty:
        return 0.0

    # Use consistent surface-face integration on the target z-plane (first plane if single-sided).
    kz = z_ks[0]
    ny = len(hex_mesh.y_nodes_mm) - 1
    nx = len(hex_mesh.x_nodes_mm) - 1
    xc = 0.5 * (hex_mesh.x_nodes_mm[:-1] + hex_mesh.x_nodes_mm[1:])
    yc = 0.5 * (hex_mesh.y_nodes_mm[:-1] + hex_mesh.y_nodes_mm[1:])
    xx_c, yy_c = np.meshgrid(xc, yc)

    active_slice = hex_mesh.elem_grid_id[k_slice] >= 0
    hit_face = active_slice & shapely.contains_xy(geom.buffer(1.0e-7), xx_c.ravel(), yy_c.ravel()).reshape(
        ny, nx
    )
    node_weights = np.zeros(len(nodal_rhs), dtype=np.float64)

    if np.any(hit_face):
        rs, cs = np.nonzero(hit_face)
        for r, c in zip(rs, cs, strict=True):
            corners = (
                int(hex_mesh.grid_to_dof[kz, r, c]),
                int(hex_mesh.grid_to_dof[kz, r, c + 1]),
                int(hex_mesh.grid_to_dof[kz, r + 1, c]),
                int(hex_mesh.grid_to_dof[kz, r + 1, c + 1]),
            )
            free_corners = [d for d in corners if d >= 0 and not dir_mask[d]]
            if free_corners:
                w = 1.0 / float(len(free_corners))
                for d in free_corners:
                    node_weights[d] += w
    else:
        # Fallback to surface vertices inside geom if terminal is narrower than 1 cell.
        ids = hex_mesh.grid_to_dof[kz].ravel()
        ids = ids[(ids >= 0) & (~dir_mask[np.maximum(ids, 0)])]
        if ids.size > 0:
            xy = hex_mesh.node_coords_mm[:2, ids]
            inside = shapely.covers(geom.buffer(1.0e-7), shapely.points(xy[0], xy[1]))
            if np.any(inside):
                node_weights[ids[inside]] = 1.0
            else:
                roi_poly = box(
                    float(hex_mesh.x_nodes_mm[0]),
                    float(hex_mesh.y_nodes_mm[0]),
                    float(hex_mesh.x_nodes_mm[-1]),
                    float(hex_mesh.y_nodes_mm[-1]),
                )
                if geom.intersects(roi_poly):
                    c_pt = geom.centroid
                    dist2 = (xy[0] - c_pt.x) ** 2 + (xy[1] - c_pt.y) ** 2
                    best = int(np.argmin(dist2))
                    if dist2[best] <= (max(hex_mesh.dx_mm, hex_mesh.dy_mm) * 1.5) ** 2:
                        node_weights[ids[best]] = 1.0

    w_sum = float(np.sum(node_weights))
    if w_sum <= 0.0:
        return 0.0
    # Positive current_a = current extracted (sink) -> negative RHS.
    nodal_rhs -= (current_a / w_sum) * node_weights
    return current_a


def _assemble_and_solve_3d(
    hex_mesh: _HexMesh3D,
    sigma_e: np.ndarray,
    sigma_j: np.ndarray,
    dir_mask: np.ndarray,
    dir_val: np.ndarray,
    nodal_rhs: np.ndarray,
    roi_box: RoiBox,
    layer_specs: Sequence[LayerCopperSpec],
    layer_z_mm: tuple[float, ...],
    nz_copper: int,
    nz_via: int,
    bc_mode: str,
    *,
    expected_free_outflow_a: float | None = None,
) -> DcFem3DResult:
    """Assemble 3D stiffness matrix, solve SPD system, and compute volumetric diagnostics & DcBalance."""
    _, basis_cls, bilinear_form, discrete_field_cls, elem_hex1_cls, _, asm, dot, grad = (
        _import_skfem()
    )

    basis = basis_cls(hex_mesh.mesh, elem_hex1_cls())
    n_qp = basis.dx.shape[1]
    sigma_field = discrete_field_cls(np.repeat(sigma_e[:, None], n_qp, axis=1))

    @bilinear_form
    def cond_form(u, v, w):
        return w.sigma * dot(grad(u), grad(v))

    k_mat = asm(cond_form, basis, sigma=sigma_field).tocsr()
    n_dofs = k_mat.shape[0]

    # Drop any disconnected floating components that have no Dirichlet reference.
    n_comp, labels = connected_components(k_mat, directed=False)
    dir_ids = np.flatnonzero(dir_mask)
    if dir_ids.size == 0:
        raise ValueError("3D FEM submodel has no Dirichlet boundary nodes.")
    active_comps = set(int(labels[d]) for d in dir_ids)
    active_dof_mask = np.isin(labels, list(active_comps))
    free_mask = active_dof_mask & (~dir_mask)
    free_ids = np.flatnonzero(free_mask)

    v_ref = float(np.mean(dir_val[dir_ids]))
    du = np.zeros(n_dofs, dtype=np.float64)
    du[dir_ids] = dir_val[dir_ids] - v_ref

    if free_ids.size > 0:
        k_ff = k_mat[free_ids][:, free_ids].tocsc()
        rhs_f = nodal_rhs[free_ids] - (k_mat[free_ids][:, dir_ids] @ du[dir_ids])
        sol_f = splu(k_ff).solve(rhs_f)
        du[free_ids] = sol_f
        res_vec = k_ff @ sol_f - rhs_f
        rhs_norm = float(np.linalg.norm(rhs_f))
        residual_norm = float(np.linalg.norm(res_vec)) / max(rhs_norm, 1.0e-15)
        solver_used = "skfem_hex1_splu"
    else:
        residual_norm = 0.0
        solver_used = "skfem_hex1_dirichlet"

    # Zero out any disconnected inactive DOFs so they do not contribute to balance or gradients.
    if not np.all(active_dof_mask):
        du[~active_dof_mask] = 0.0

    u = np.where(active_dof_mask, du + v_ref, 0.0)

    # Exact KCL and Joule power balance on the active DOF set (evaluated on shifted du to avoid DC offset cancellation).
    r_all = k_mat @ du
    max_node_imb = (
        float(np.max(np.abs(r_all[free_ids] - nodal_rhs[free_ids]))) if free_ids.size > 0 else 0.0
    )
    dir_currents = r_all[dir_ids]
    free_in_current = float(np.sum(nodal_rhs[free_ids])) if free_ids.size > 0 else 0.0
    dropped_rhs_a = float(np.sum(np.abs(nodal_rhs[~free_mask])))
    applied_free_outflow_a = (
        float(-np.sum(nodal_rhs[free_ids][nodal_rhs[free_ids] < 0.0]))
        if free_ids.size > 0
        else 0.0
    )
    outflow_mismatch_a = (
        abs(applied_free_outflow_a - expected_free_outflow_a)
        if expected_free_outflow_a is not None
        else 0.0
    )
    port_imb = float(abs(np.sum(dir_currents) + free_in_current)) + max(
        dropped_rhs_a, outflow_mismatch_a
    )

    joule_power_w = float(du @ r_all)
    work_ext_w = float(du[dir_ids] @ dir_currents) + (
        float(du[free_ids] @ nodal_rhs[free_ids]) if free_ids.size > 0 else 0.0
    )
    work_error_w = abs(work_ext_w - joule_power_w)

    # Volumetric element gradients, 3D current density |J|_3D, and quadrature Joule power.
    grad_u = basis.interpolate(du).grad  # shape (3, n_elems, n_qp) in V/m
    grad_sq = np.sum(grad_u * grad_u, axis=0)  # (n_elems, n_qp)
    elem_joule_w = np.sum(sigma_e[:, None] * grad_sq * basis.dx, axis=1)
    power_map_error_w = abs(float(np.sum(elem_joule_w)) - joule_power_w)

    j_qp_a_per_mm2 = sigma_j[:, None] * np.sqrt(grad_sq) * 1.0e-6
    elem_j_mag = np.mean(j_qp_a_per_mm2, axis=1)

    # Report volumetric peak |J|_3D across active elements (quadrature-point peak captures 3D corners).
    peak_j_3d = float(np.max(j_qp_a_per_mm2)) if j_qp_a_per_mm2.size > 0 else 0.0
    if np.any(hex_mesh.elem_is_via):
        # Include both via barrel/fill elements and directly abutting copper-pad junction elements.
        via_krc = hex_mesh.elem_krc[hex_mesh.elem_is_via]
        via_xy = set(zip(via_krc[:, 1].tolist(), via_krc[:, 2].tolist(), strict=True))
        via_ks = set(via_krc[:, 0].tolist())
        adj_ks = via_ks | {k - 1 for k in via_ks} | {k + 1 for k in via_ks}
        junction_mask = hex_mesh.elem_is_via.copy()
        for e_idx, (ek, er, ec) in enumerate(hex_mesh.elem_krc):
            if not junction_mask[e_idx] and int(ek) in adj_ks and (int(er), int(ec)) in via_xy:
                junction_mask[e_idx] = True
        via_peak_j_3d = float(np.max(j_qp_a_per_mm2[junction_mask]))
    else:
        via_peak_j_3d = 0.0

    # Source / total current metrics.
    source_current_a = float(np.sum(dir_currents[dir_currents > 0.0]))
    if free_ids.size > 0:
        pos_f = nodal_rhs[free_ids]
        source_current_a += float(np.sum(pos_f[pos_f > 0.0]))
    sink_current_a = float(-np.sum(dir_currents[dir_currents < 0.0]))
    if free_ids.size > 0:
        neg_f = nodal_rhs[free_ids]
        sink_current_a += float(-np.sum(neg_f[neg_f < 0.0]))
    total_current_a = max(source_current_a, sink_current_a)

    i_scale = max(total_current_a, expected_free_outflow_a or 0.0, 1.0e-12)
    p_scale = max(abs(joule_power_w), 1.0e-18)
    tol = 1.0e-10
    balance = DcBalance(
        max_node_imbalance_a=max_node_imb,
        port_imbalance_a=port_imb,
        work_error_w=work_error_w,
        power_map_error_w=power_map_error_w,
        passed=(
            max_node_imb <= tol * i_scale
            and port_imb <= tol * i_scale
            and work_error_w <= tol * p_scale
            and power_map_error_w <= tol * p_scale
        ),
    )

    eff_r = joule_power_w / (total_current_a * total_current_a) if total_current_a > 1.0e-12 else 0.0
    u_active = u[active_dof_mask]
    max_v_drop = float(np.max(u_active) - np.min(u_active)) if u_active.size > 0 else 0.0

    # Vertical potential gradient (max |V(z_top) - V(z_bot)| across any copper column).
    vertical_drop_v = 0.0
    for k_lo, k_hi in hex_mesh.layer_z_node_ranges:
        if k_hi <= k_lo:
            continue
        sub_dofs = hex_mesh.grid_to_dof[k_lo : k_hi + 1]  # (nz_l+1, ny+1, nx+1)
        valid = sub_dofs >= 0
        # Only columns that have at least 2 active z-nodes in this copper layer.
        safe_ids = np.where(valid, sub_dofs, 0)
        act_valid = valid & active_dof_mask[safe_ids]
        col_counts = np.sum(act_valid, axis=0)
        valid_cols = col_counts >= 2
        if not np.any(valid_cols):
            continue
        vals = np.where(act_valid, u[safe_ids], np.nan)[:, valid_cols]
        col_span = np.nanmax(vals, axis=0) - np.nanmin(vals, axis=0)
        if col_span.size > 0:
            vertical_drop_v = max(vertical_drop_v, float(np.max(col_span)))

    elem_centers_mm = hex_mesh.mesh.p[:, hex_mesh.mesh.t].mean(axis=1) * 1.0e3

    return DcFem3DResult(
        roi_box=roi_box,
        layer_names=tuple(s.name for s in layer_specs),
        layer_thicknesses_m=tuple(float(s.thickness_m) for s in layer_specs),
        layer_z_mm=layer_z_mm,
        dx_mm=hex_mesh.dx_mm,
        dy_mm=hex_mesh.dy_mm,
        nz_copper=nz_copper,
        nz_via=nz_via,
        n_dofs=n_dofs,
        n_elements=int(hex_mesh.mesh.nelements),
        effective_resistance_ohm=eff_r,
        max_voltage_drop_v=max_v_drop,
        vertical_voltage_drop_v=vertical_drop_v,
        peak_current_density_3d_a_per_mm2=peak_j_3d,
        via_peak_current_density_3d_a_per_mm2=via_peak_j_3d,
        joule_power_w=joule_power_w,
        total_current_a=total_current_a,
        source_current_a=source_current_a,
        bc_mode=bc_mode,
        solver_used=solver_used,
        residual_norm=residual_norm,
        balance=balance,
        node_coords_mm=hex_mesh.node_coords_mm,
        node_voltage_v=u,
        element_centers_mm=elem_centers_mm,
        element_j_mag_a_per_mm2=elem_j_mag,
        element_joule_power_w=elem_joule_w,
    )


def solve_dc_fem_3d(
    layers: Sequence[LayerCopperSpec],
    vias: Sequence[ViaSpec] = (),
    sources: Sequence[TerminalSpec] = (),
    sinks: Sequence[TerminalSpec] = (),
    *,
    bounds_mm: tuple[float, float, float, float] | None = None,
    temp_c: float | np.ndarray = 25.0,
    default_board_thickness_mm: float = 1.6,
    config: Roi3DConfig | None = None,
    pad_surface: PadSurface = "outer",
) -> DcFem3DResult:
    """Solve standalone 3D volumetric DC conduction on extruded copper layers and 3D vias."""
    cfg = config or Roi3DConfig()
    layer_specs = [coerce_layer_spec(layer) for layer in layers]
    if not layer_specs:
        raise ValueError("At least one copper layer is required.")
    via_specs = [coerce_via_spec(v, i) for i, v in enumerate(vias)]
    layer_z_mm = resolve_layer_z_mm(layer_specs, default_board_thickness_mm)
    layer_index = {spec.name: i for i, spec in enumerate(layer_specs)}

    if bounds_mm is None:
        all_geoms: list[Any] = []
        for spec in layer_specs:
            all_geoms.extend(to_polygon_geom(p) for p in spec.polygons)
            all_geoms.extend(trace_to_polygon(t) for t in spec.traces)
        non_empty = [g for g in all_geoms if not g.is_empty]
        if not non_empty:
            raise ValueError("No copper geometry found to determine bounds_mm.")
        xmin, ymin, xmax, ymax = unary_union(non_empty).bounds
    else:
        xmin, ymin, xmax, ymax = (float(v) for v in bounds_mm)

    roi_box = RoiBox(xmin_mm=xmin, ymin_mm=ymin, xmax_mm=xmax, ymax_mm=ymax, reason="standalone_3d")
    dx_mm = cfg.dx_mm if cfg.dx_mm is not None else max(min(roi_box.width_mm, roi_box.height_mm) / 16.0, 0.02)
    dy_mm = cfg.dy_mm if cfg.dy_mm is not None else dx_mm

    hex_mesh = _build_3d_hex_mesh(
        layer_specs=layer_specs,
        layer_z_mm=layer_z_mm,
        vias=via_specs,
        roi_box=roi_box,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        nz_copper=cfg.nz_copper,
        nz_via=cfg.nz_via,
        max_dofs_3d=cfg.max_dofs_3d,
        strict_dof_limit=cfg.strict_dof_limit,
    )
    sigma_e, sigma_j = _evaluate_element_conductivities(hex_mesh, layer_specs, temp_c)

    n_dofs = hex_mesh.mesh.nvertices
    n_layers = len(layer_specs)
    dir_mask = np.zeros(n_dofs, dtype=bool)
    dir_val = np.zeros(n_dofs, dtype=np.float64)
    nodal_rhs = np.zeros(n_dofs, dtype=np.float64)

    for src in sources:
        if src.layer in layer_index and src.voltage_v is not None:
            _apply_surface_dirichlet_terminal(
                hex_mesh, src, layer_index[src.layer], n_layers, pad_surface, dir_mask, dir_val
            )

    has_neumann = False
    for snk in sinks:
        if snk.layer not in layer_index:
            continue
        l_i = layer_index[snk.layer]
        if snk.voltage_v is not None and snk.current_a is None:
            _apply_surface_dirichlet_terminal(
                hex_mesh, snk, l_i, n_layers, pad_surface, dir_mask, dir_val
            )
        elif snk.current_a is not None:
            applied = _apply_surface_neumann_terminal(
                hex_mesh,
                snk,
                l_i,
                n_layers,
                pad_surface,
                float(snk.current_a),
                dir_mask,
                nodal_rhs,
            )
            if abs(applied) > 0.0:
                has_neumann = True

    return _assemble_and_solve_3d(
        hex_mesh=hex_mesh,
        sigma_e=sigma_e,
        sigma_j=sigma_j,
        dir_mask=dir_mask,
        dir_val=dir_val,
        nodal_rhs=nodal_rhs,
        roi_box=roi_box,
        layer_specs=layer_specs,
        layer_z_mm=layer_z_mm,
        nz_copper=cfg.nz_copper,
        nz_via=cfg.nz_via,
        bc_mode="flux_matched" if has_neumann else "dirichlet",
    )


def _interp_coarse_v(
    coarse_result: DcIr25DResult,
    l_idx: int,
    x_mm: float,
    y_mm: float,
) -> float | None:
    """Bilinearly interpolate coarse 2.5D voltage on layer *l_idx* at (x_mm, y_mm)."""
    xs = coarse_result.x_coords_mm
    ys = coarse_result.y_coords_mm
    v_layer = coarse_result.voltage_v[l_idx]
    act_layer = coarse_result.active_mask[l_idx]
    nx_c, ny_c = len(xs), len(ys)

    c_hi = int(np.searchsorted(xs, x_mm))
    r_hi = int(np.searchsorted(ys, y_mm))
    c0 = max(0, min(c_hi - 1, nx_c - 1))
    c1 = max(0, min(c_hi, nx_c - 1))
    r0 = max(0, min(r_hi - 1, ny_c - 1))
    r1 = max(0, min(r_hi, ny_c - 1))

    tx = float(np.clip((x_mm - xs[c0]) / (xs[c1] - xs[c0]) if c1 != c0 else 0.0, 0.0, 1.0))
    ty = float(np.clip((y_mm - ys[r0]) / (ys[r1] - ys[r0]) if r1 != r0 else 0.0, 0.0, 1.0))

    w_sum = 0.0
    v_sum = 0.0
    for rr, cc, w in (
        (r0, c0, (1.0 - tx) * (1.0 - ty)),
        (r0, c1, tx * (1.0 - ty)),
        (r1, c0, (1.0 - tx) * ty),
        (r1, c1, tx * ty),
    ):
        if act_layer[rr, cc] and np.isfinite(v_layer[rr, cc]):
            v_sum += w * float(v_layer[rr, cc])
            w_sum += w
    if w_sum > 1.0e-12:
        return v_sum / w_sum

    # Fallback to nearest active coarse cell within 1.6 coarse cells.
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


def solve_dc_fem_3d_roi(
    board: BoardGeometry,
    net: str,
    coarse_result: DcIr25DResult,
    roi_box: RoiBox,
    resolved_sources: Sequence[TerminalSpec] = (),
    resolved_sinks: Sequence[TerminalSpec] = (),
    *,
    temp_c: float | np.ndarray = 25.0,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    config: Roi3DConfig | None = None,
    bc_mode: Roi3DBcMode | None = None,
    pad_surface: PadSurface = "outer",
) -> DcFem3DResult | None:
    """Couple a local 3D volumetric FEM submodel to a coarse 2.5D DC IR solution on *roi_box*."""
    cfg = config or Roi3DConfig()
    eff_bc_mode: Roi3DBcMode = bc_mode if bc_mode is not None else cfg.bc_mode

    xs_c = coarse_result.x_coords_mm
    ys_c = coarse_result.y_coords_mm
    dx_c = coarse_result.dx_mm
    dy_c = coarse_result.dy_mm
    x0_grid = float(xs_c[0] - 0.5 * dx_c)
    y0_grid = float(ys_c[0] - 0.5 * dy_c)
    n_layers, ny_c, nx_c = coarse_result.voltage_v.shape

    # Snap ROI bounds to coarse cell faces for exact boundary flux transfer.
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

    if not np.any(coarse_result.active_mask[:, r_start:r_end, c_start:c_end]):
        return None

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
    via_specs = [coerce_via_spec(v, i) for i, v in enumerate(net_vias)]
    layer_z_mm = resolve_layer_z_mm(layer_specs, default_board_thickness_mm)
    layer_index = {spec.name: i for i, spec in enumerate(layer_specs)}

    dx_3d = cfg.dx_mm if cfg.dx_mm is not None else max(min(dx_c, dy_c) / 3.0, 0.05)
    dy_3d = cfg.dy_mm if cfg.dy_mm is not None else dx_3d

    try:
        hex_mesh = _build_3d_hex_mesh(
            layer_specs=layer_specs,
            layer_z_mm=layer_z_mm,
            vias=via_specs,
            roi_box=snapped_box,
            dx_mm=dx_3d,
            dy_mm=dy_3d,
            nz_copper=cfg.nz_copper,
            nz_via=cfg.nz_via,
            max_dofs_3d=cfg.max_dofs_3d,
            strict_dof_limit=cfg.strict_dof_limit,
        )
    except ValueError as exc:
        if "No active conductive 3D elements" in str(exc):
            return None
        raise

    sigma_e, sigma_j = _evaluate_element_conductivities(
        hex_mesh, layer_specs, temp_c, coarse_result=coarse_result
    )

    n_dofs = hex_mesh.mesh.nvertices
    dir_mask = np.zeros(n_dofs, dtype=bool)
    dir_val = np.zeros(n_dofs, dtype=np.float64)
    nodal_rhs = np.zeros(n_dofs, dtype=np.float64)

    # 1. Preserve internal original voltage sources on physical copper surface inside ROI.
    from eprjphys.solvers.mesh_geometry import terminal_to_mask

    for src in resolved_sources:
        if src.layer not in layer_index or src.voltage_v is None:
            continue
        l_i = layer_index[src.layer]
        c_t = terminal_to_mask(src.region, xs_c, ys_c, dx_c, dy_c) & coarse_result.active_mask[l_i]
        if np.any(c_t[r_start:r_end, c_start:c_end]):
            _apply_surface_dirichlet_terminal(
                hex_mesh, src, l_i, n_layers, pad_surface, dir_mask, dir_val
            )

    # 2. Transfer coarse boundary voltages / fluxes onto the 3D ROI perimeter vertical faces
    #    in two passes: Pass 1 pins all Dirichlet faces; Pass 2 distributes outflow onto
    #    the remaining strictly free vertices (~dir_mask).
    if np.ndim(temp_c) == 0:
        temp_coarse_arr = np.full((n_layers, ny_c, nx_c), float(temp_c), dtype=np.float64)
    else:
        temp_coarse_arr = np.asarray(temp_c, dtype=np.float64)

    rho_20 = copper_resistivity(20.0)
    sigma_c = np.empty_like(temp_coarse_arr)
    for l_i, spec in enumerate(layer_specs):
        alpha = float(spec.tcr_per_c) if spec.tcr_per_c is not None else CU_ALPHA_20C
        sigma_c[l_i] = 1.0 / (rho_20 * (1.0 + alpha * (temp_coarse_arr[l_i] - 20.0)))

    dx_c_m = mm_to_m(dx_c)
    dy_c_m = mm_to_m(dy_c)
    thicknesses_m = [float(spec.thickness_m) for spec in layer_specs]
    nx_f = len(hex_mesh.x_nodes_mm) - 1
    ny_f = len(hex_mesh.y_nodes_mm) - 1
    xc_f = 0.5 * (hex_mesh.x_nodes_mm[:-1] + hex_mesh.x_nodes_mm[1:])
    yc_f = 0.5 * (hex_mesh.y_nodes_mm[:-1] + hex_mesh.y_nodes_mm[1:])

    has_outflow_faces = False
    outflow_face_dofs: list[tuple[int, np.ndarray]] = []
    pending_outflow_faces: list[
        tuple[int, float, list[tuple[int, int, int, int]], set[int]]
    ] = []

    def _assign_dirichlet_dofs(l_i: int, dofs: np.ndarray) -> None:
        for d in dofs:
            v_int = _interp_coarse_v(
                coarse_result,
                l_i,
                float(hex_mesh.node_coords_mm[0, d]),
                float(hex_mesh.node_coords_mm[1, d]),
            )
            if v_int is not None:
                dir_mask[d] = True
                dir_val[d] = v_int

    def _classify_perimeter_face(
        l_i: int,
        r_in: int,
        c_in: int,
        r_out: int,
        c_out: int,
        is_x_face: bool,
        side: Literal["left", "right", "bottom", "top"],
        fine_indices: np.ndarray,
    ) -> None:
        if not (
            coarse_result.active_mask[l_i, r_in, c_in]
            and coarse_result.active_mask[l_i, r_out, c_out]
        ):
            return
        if fine_indices.size == 0:
            return

        k_lo, k_hi = hex_mesh.layer_z_node_ranges[l_i]
        # Collect active vertical face quads and vertices on this perimeter segment.
        face_quads: list[tuple[int, int, int, int]] = []
        face_verts_set: set[int] = set()

        for k_s in range(k_lo, k_hi):
            for idx_f in fine_indices:
                if side == "left":
                    if hex_mesh.elem_grid_id[k_s, idx_f, 0] < 0:
                        continue
                    q = (
                        int(hex_mesh.grid_to_dof[k_s, idx_f, 0]),
                        int(hex_mesh.grid_to_dof[k_s, idx_f + 1, 0]),
                        int(hex_mesh.grid_to_dof[k_s + 1, idx_f, 0]),
                        int(hex_mesh.grid_to_dof[k_s + 1, idx_f + 1, 0]),
                    )
                elif side == "right":
                    if hex_mesh.elem_grid_id[k_s, idx_f, nx_f - 1] < 0:
                        continue
                    q = (
                        int(hex_mesh.grid_to_dof[k_s, idx_f, nx_f]),
                        int(hex_mesh.grid_to_dof[k_s, idx_f + 1, nx_f]),
                        int(hex_mesh.grid_to_dof[k_s + 1, idx_f, nx_f]),
                        int(hex_mesh.grid_to_dof[k_s + 1, idx_f + 1, nx_f]),
                    )
                elif side == "bottom":
                    if hex_mesh.elem_grid_id[k_s, 0, idx_f] < 0:
                        continue
                    q = (
                        int(hex_mesh.grid_to_dof[k_s, 0, idx_f]),
                        int(hex_mesh.grid_to_dof[k_s, 0, idx_f + 1]),
                        int(hex_mesh.grid_to_dof[k_s + 1, 0, idx_f]),
                        int(hex_mesh.grid_to_dof[k_s + 1, 0, idx_f + 1]),
                    )
                else:  # top
                    if hex_mesh.elem_grid_id[k_s, ny_f - 1, idx_f] < 0:
                        continue
                    q = (
                        int(hex_mesh.grid_to_dof[k_s, ny_f, idx_f]),
                        int(hex_mesh.grid_to_dof[k_s, ny_f, idx_f + 1]),
                        int(hex_mesh.grid_to_dof[k_s + 1, ny_f, idx_f]),
                        int(hex_mesh.grid_to_dof[k_s + 1, ny_f, idx_f + 1]),
                    )
                if all(d >= 0 for d in q):
                    face_quads.append(q)
                    face_verts_set.update(q)

        if not face_quads:
            return

        s1 = float(sigma_c[l_i, r_in, c_in])
        s2 = float(sigma_c[l_i, r_out, c_out])
        s_harm = (2.0 * s1 * s2) / (s1 + s2)
        g_face = (
            s_harm
            * thicknesses_m[l_i]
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

        if eff_bc_mode == "flux_matched" and i_into_roi < -1.0e-12:
            pending_outflow_faces.append((l_i, -i_into_roi, face_quads, face_verts_set))
        else:
            d_arr = np.array(sorted(face_verts_set), dtype=np.int64)
            _assign_dirichlet_dofs(l_i, d_arr)

    fine_rows_for_c = [
        np.flatnonzero(
            (yc_f >= y0_grid + rc * dy_c - 1.0e-9) & (yc_f <= y0_grid + (rc + 1) * dy_c + 1.0e-9)
        )
        for rc in range(r_start, r_end)
    ]
    fine_cols_for_c = [
        np.flatnonzero(
            (xc_f >= x0_grid + cc * dx_c - 1.0e-9) & (xc_f <= x0_grid + (cc + 1) * dx_c + 1.0e-9)
        )
        for cc in range(c_start, c_end)
    ]

    # Pass 1: classify all four perimeter sides and pin all Dirichlet faces.
    for l_i in range(n_layers):
        if c_start > 0:
            for idx_r, rc in enumerate(range(r_start, r_end)):
                _classify_perimeter_face(
                    l_i, rc, c_start, rc, c_start - 1, True, "left", fine_rows_for_c[idx_r]
                )
        if c_end < nx_c:
            for idx_r, rc in enumerate(range(r_start, r_end)):
                _classify_perimeter_face(
                    l_i, rc, c_end - 1, rc, c_end, True, "right", fine_rows_for_c[idx_r]
                )
        if r_start > 0:
            for idx_c, cc in enumerate(range(c_start, c_end)):
                _classify_perimeter_face(
                    l_i, r_start, cc, r_start - 1, cc, False, "bottom", fine_cols_for_c[idx_c]
                )
        if r_end < ny_c:
            for idx_c, cc in enumerate(range(c_start, c_end)):
                _classify_perimeter_face(
                    l_i, r_end - 1, cc, r_end, cc, False, "top", fine_cols_for_c[idx_c]
                )

    # 3. Preserve internal original current sinks on physical copper surface inside ROI
    #    (applied after Pass 1 so perimeter Dirichlet faces cannot overwrite sink RHS).
    expected_internal_sink_a = 0.0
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
        i_eff = float(snk.current_a) * (float(n_in_c) / float(n_total_c))
        applied_sink = _apply_surface_neumann_terminal(
            hex_mesh, snk, l_i, n_layers, pad_surface, i_eff, dir_mask, nodal_rhs
        )
        if applied_sink > 0.0:
            expected_internal_sink_a += applied_sink

    # Pass 2: distribute each outflow face's i_out onto remaining strictly free vertices (~dir_mask),
    # or fall back to Dirichlet when a face has no free vertices.
    raw_perimeter_outflow_a = 0.0
    for l_i, i_out, face_quads, face_verts_set in pending_outflow_faces:
        w_local: dict[int, float] = {}
        for q in face_quads:
            free_q = [d for d in q if not dir_mask[d]]
            if free_q:
                wq = 1.0 / float(len(free_q))
                for d in free_q:
                    w_local[d] = w_local.get(d, 0.0) + wq
        w_tot = sum(w_local.values())
        if w_tot > 0.0:
            has_outflow_faces = True
            raw_perimeter_outflow_a += i_out
            d_arr = np.fromiter(w_local.keys(), dtype=np.int64)
            for d, w in w_local.items():
                nodal_rhs[d] -= i_out * (w / w_tot)
            outflow_face_dofs.append((l_i, d_arr))
        else:
            d_arr = np.array(sorted(face_verts_set), dtype=np.int64)
            _assign_dirichlet_dofs(l_i, d_arr)

    # Safety fallback if no Dirichlet nodes were found on the perimeter or interior.
    if not np.any(dir_mask):
        for l_i, d_arr in outflow_face_dofs:
            nodal_rhs[d_arr] = 0.0
            _assign_dirichlet_dofs(l_i, d_arr)
        has_outflow_faces = False
        raw_perimeter_outflow_a = 0.0
        if not np.any(dir_mask):
            return None

    return _assemble_and_solve_3d(
        hex_mesh=hex_mesh,
        sigma_e=sigma_e,
        sigma_j=sigma_j,
        dir_mask=dir_mask,
        dir_val=dir_val,
        nodal_rhs=nodal_rhs,
        roi_box=snapped_box,
        layer_specs=layer_specs,
        layer_z_mm=layer_z_mm,
        nz_copper=cfg.nz_copper,
        nz_via=cfg.nz_via,
        bc_mode=eff_bc_mode if has_outflow_faces else "dirichlet",
        expected_free_outflow_a=expected_internal_sink_a + raw_perimeter_outflow_a,
    )


__all__ = [
    "DcFem3DResult",
    "PadSurface",
    "Roi3DBcMode",
    "Roi3DConfig",
    "solve_dc_fem_3d",
    "solve_dc_fem_3d_roi",
]
