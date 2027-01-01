"""Grid, conductance, via, and CSR assembly stages for CachedThermalModel.from_specs."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import Via
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.collision_3d import BoardSurface3D, check_solid_manifold
from eprjphys.solvers.dc_ir_25d import ViaSpec
from eprjphys.solvers.field_operator import branch_terms
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.raster_ops import geometry_map
from eprjphys.solvers.thermal_3d_mesh_voxel import (
    DEFAULT_CONTACT_TOL_MM,
    DEFAULT_MAX_TOTAL_VOXELS,
    DEFAULT_MAX_VOXELS_PER_SOLID,
    Assembled3DVoxelNetwork,
    Solid3DThermalSpec,
    assemble_3d_voxel_network,
)
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_MAX_SOLID_VOXELS,
    K_ALUMINUM_W_PER_MK,
    RHO_CP_ALUMINUM_J_PER_M3K,
    AirGapSpec,
    ThermalInterfaceSpec,
    ThermalSolid3DSpec,
    VoxelSolidMesh,
    build_parametric_heatsink_solid,
    voxelize_solid_spec,
)
from eprjphys.solvers.thermal_contact_overlap import _SurfaceDeviceSpec
from eprjphys.solvers.thermal_convection import (
    _coerce_thermal_via,
    _via_contact_nodes,
    _via_wall_samples,
)
from eprjphys.solvers.thermal_model_devices import (
    assemble_solid_and_boundary_couplings,
    register_heat_sources_and_devices,
)
from eprjphys.solvers.thermal_specs import (
    CELSIUS_TO_KELVIN,
    BoardHeatSinkSpec,
    ChassisContactSpec,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    default_thermal_material_props,
)
from eprjphys.solvers.thermal_waveforms import _JunctionNodeSpec
from eprjphys.solvers.via_check import via_barrel_area_m2


def build_thermal_model_from_specs(
    cls: type[Any],
    layers: Sequence[ThermalLayerSpec],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    heat_sources: Sequence[HeatSourceSpec] = (),
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
    foil_graphs: Mapping[int, Any] | None = None,
    solids_3d: Sequence[ThermalSolid3DSpec] = (),
    air_gaps: Sequence[AirGapSpec] = (),
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    solid_3d_specs: Sequence[Solid3DThermalSpec] = (),
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    chassis_contacts: Sequence[ChassisContactSpec] = (),
) -> Any:
    if not layers:
        raise ValueError("At least one thermal layer is required.")
    if dx_mm <= 0.0 or dy_mm <= 0.0:
        raise ValueError("Grid spacing dx_mm and dy_mm must be positive.")
    if not math.isfinite(ambient_temp_c) or float(ambient_temp_c) <= -CELSIUS_TO_KELVIN:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")

    mats = materials or default_thermal_material_props()
    x_arr = np.asarray(x_coords_mm, dtype=np.float64)
    y_arr = np.asarray(y_coords_mm, dtype=np.float64)
    nx = len(x_arr)
    ny = len(y_arr)
    n_layers = len(layers)
    n_grid = n_layers * ny * nx

    if n_grid > max_grid_cells:
        raise ValueError(
            f"Thermal grid size {n_layers}x{ny}x{nx}={n_grid} exceeds "
            f"max_grid_cells={max_grid_cells}."
        )

    layer_names = tuple(layer.name for layer in layers)
    if len(set(layer_names)) != len(layer_names):
        raise ValueError("Thermal layer names must be unique.")
    layer_idx = {name: i for i, name in enumerate(layer_names)}

    t_cu = np.array([float(layer.copper_thickness_m) for layer in layers], dtype=np.float64)
    if np.any(t_cu <= 0.0):
        raise ValueError("All layer copper thicknesses must be positive.")

    k_cu_arr = np.array(
        [
            float(layer.k_cu_w_per_mk)
            if layer.k_cu_w_per_mk is not None
            else mats.k_cu_w_per_mk
            for layer in layers
        ],
        dtype=np.float64,
    )
    k_diel_xy_arr = np.array(
        [
            float(layer.k_diel_xy_w_per_mk)
            if layer.k_diel_xy_w_per_mk is not None
            else mats.k_fr4_xy_w_per_mk
            for layer in layers
        ],
        dtype=np.float64,
    )
    k_diel_z_arr = np.array(
        [
            float(layer.k_diel_z_w_per_mk)
            if layer.k_diel_z_w_per_mk is not None
            else mats.k_fr4_z_w_per_mk
            for layer in layers
        ],
        dtype=np.float64,
    )
    if np.any(k_cu_arr <= 0.0) or np.any(k_diel_xy_arr <= 0.0) or np.any(k_diel_z_arr <= 0.0):
        raise ValueError("All per-layer thermal conductivities must be positive.")

    if all(layer.z_mm is not None for layer in layers):
        layer_z_mm = tuple(float(layer.z_mm) for layer in layers)  # type: ignore[arg-type]
    elif n_layers == 1:
        layer_z_mm = (0.0,)
    else:
        step = float(default_board_thickness_mm) / float(n_layers - 1)
        layer_z_mm = tuple(i * step for i in range(n_layers))

    f_cu = np.zeros((n_layers, ny, nx), dtype=np.float64)
    for l_i, layer in enumerate(layers):
        if np.ndim(layer.copper_fill) == 0:
            f_cu[l_i] = np.clip(float(layer.copper_fill), 0.0, 1.0)
        else:
            arr = np.asarray(layer.copper_fill, dtype=np.float64)
            if arr.shape != (ny, nx):
                raise ValueError(
                    f"Layer {layer.name!r} copper_fill shape {arr.shape} != {(ny, nx)}."
                )
            f_cu[l_i] = np.clip(arr, 0.0, 1.0)

    dx_m = mm_to_m(dx_mm)
    dy_m = mm_to_m(dy_mm)
    cell_area_m2 = dx_m * dy_m

    if n_layers == 1:
        dz_m = np.zeros(0, dtype=np.float64)
        t_diel_share = np.array([mm_to_m(default_board_thickness_mm)], dtype=np.float64)
    else:
        dz_m = np.array(
            [
                max(mm_to_m(abs(layer_z_mm[i + 1] - layer_z_mm[i])), 1.0e-5)
                for i in range(n_layers - 1)
            ],
            dtype=np.float64,
        )
        t_diel_gap = np.maximum(dz_m - 0.5 * (t_cu[:-1] + t_cu[1:]), 1.0e-6)
        t_diel_share = np.zeros(n_layers, dtype=np.float64)
        t_diel_share[0] = 0.5 * t_diel_gap[0]
        t_diel_share[-1] = 0.5 * t_diel_gap[-1]
        for l_i in range(1, n_layers - 1):
            t_diel_share[l_i] = 0.5 * (t_diel_gap[l_i - 1] + t_diel_gap[l_i])

    kt_xy = (
        f_cu * k_cu_arr[:, None, None] * t_cu[:, None, None]
        + (1.0 - f_cu) * k_diel_xy_arr[:, None, None] * t_cu[:, None, None]
        + k_diel_xy_arr[:, None, None] * t_diel_share[:, None, None]
    )
    geometry_by_layer = {}
    for i, layer in enumerate(layers):
        geometry = getattr(layer.copper_fill, "copper_geometry", None)
        if geometry is not None and k_cu_arr[i] > k_diel_xy_arr[i]:
            # Keep the dielectric sheet on the regular lattice. Only the
            # physically open copper faces get the excess foil conductivity.
            kt_xy[i] = k_diel_xy_arr[i] * (t_cu[i] + t_diel_share[i])
            geometry_by_layer[i] = geometry

    def discretize(i):
        return i, geometry_by_layer[i].discretize(f_cu[i], x_arr, y_arr, dx_mm, dy_mm)

    foil = dict(geometry_map(
        discretize, list(geometry_by_layer), parallel=n_grid >= 8192
    ))

    a_board: np.ndarray | None = None
    if board_area_fraction is not None:
        a_board = np.clip(np.asarray(board_area_fraction, dtype=np.float64), 0.0, 1.0)
        if a_board.shape != (ny, nx):
            raise ValueError(f"board_area_fraction shape {a_board.shape} != {(ny, nx)}.")

    edge_perim: np.ndarray | None = None
    if edge_perimeter_m is not None:
        edge_perim = np.maximum(np.asarray(edge_perimeter_m, dtype=np.float64), 0.0)
        if edge_perim.shape != (ny, nx):
            raise ValueError(f"edge_perimeter_m shape {edge_perim.shape} != {(ny, nx)}.")

    char_len_override: float | None = None
    if (
        a_board is not None
        and edge_perim is not None
        and mats.convection_char_length_m is None
        and mats.convection_orientation != "vertical"
    ):
        perim_tot = float(edge_perim.sum())
        area_tot = float(a_board.sum()) * cell_area_m2
        if perim_tot > 1.0e-6 and area_tot > 1.0e-8:
            char_len_override = max(area_tot / perim_tot, 1.0e-4)

    if a_board is not None:
        # No dielectric bridge across a slot or outside the outline.
        a_cond = a_board
        kt_xy *= a_cond[None, :, :]
    else:
        a_cond = None

    node_id = np.arange(n_grid, dtype=np.int32).reshape((n_layers, ny, nx))

    device_power_map_w = np.zeros((n_layers, ny, nx), dtype=np.float64)
    junction_specs: list[_JunctionNodeSpec] = []
    surface_specs: list[_SurfaceDeviceSpec] = []
    junction_footprints_mm: dict[str, tuple[float, float, float, float]] = {}

    # Collect explicit 3D solids plus any parametric heatsinks generated from
    # DevicePowerIntent / HeatSourceSpec fin geometry fields.
    effective_solids_3d: list[ThermalSolid3DSpec] = list(solids_3d)
    explicitly_attached_juncs: set[str] = set()
    for s_spec in effective_solids_3d:
        explicitly_attached_juncs.update(s_spec.attach_junctions)

    for src in heat_sources:
        if src.power_w <= 0.0:
            continue
        has_fin_spec = (
            src.heatsink_fin_height_mm is not None and float(src.heatsink_fin_height_mm) > 0.0
        )
        if not has_fin_spec or src.name in explicitly_attached_juncs:
            continue
        # Infer footprint (cx, cy, w, h) in mm for the parametric heatsink.
        if isinstance(src.region, tuple) and len(src.region) == 4:
            rcx, rcy, rw, rh = (float(v) for v in src.region)
        elif isinstance(src.region, BaseGeometry):
            b0, b1, b2, b3 = src.region.bounds
            rcx, rcy = 0.5 * (b0 + b2), 0.5 * (b1 + b3)
            rw, rh = max(b2 - b0, dx_mm), max(b3 - b1, dy_mm)
        else:
            rcx = float(0.5 * (x_arr[0] + x_arr[-1]))
            rcy = float(0.5 * (y_arr[0] + y_arr[-1]))
            side = (
                math.sqrt(float(src.body_area_mm2))
                if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0
                else max(dx_mm, dy_mm)
            )
            rw, rh = side, side
        if src.heatsink_footprint_mm is not None:
            hs_fp = (float(src.heatsink_footprint_mm[0]), float(src.heatsink_footprint_mm[1]))
        else:
            hs_fp = (max(rw, 1.0), max(rh, 1.0))
        l_src_i = layer_idx.get(src.layer, 0)
        is_bot = n_layers > 1 and l_src_i == n_layers - 1
        base_z = (
            float(board_surface_3d.bottom_z_mm if is_bot else board_surface_3d.top_z_mm)
            if board_surface_3d is not None
            else float(layer_z_mm[l_src_i])
        )
        fin_dens = (
            float(src.heatsink_fin_density_per_cm)
            if src.heatsink_fin_density_per_cm is not None
            else 2.0
        )
        hs_k = (
            float(src.heatsink_conductivity_w_per_mk)
            if src.heatsink_conductivity_w_per_mk is not None
            else K_ALUMINUM_W_PER_MK
        )
        hs_base_t = (
            float(src.heatsink_base_thickness_mm)
            if src.heatsink_base_thickness_mm is not None
            else 2.0
        )
        hs_rcp = (
            float(src.heatsink_rho_cp_j_per_m3k)
            if src.heatsink_rho_cp_j_per_m3k is not None
            else RHO_CP_ALUMINUM_J_PER_M3K
        )
        attach_j = (src.name,) if src.theta_jb_c_per_w is not None else ()
        attach_l = None if attach_j else src.layer
        hs_spec = build_parametric_heatsink_solid(
            name=f"heatsink_{src.name}",
            center_xy_mm=(rcx, rcy),
            footprint_mm=hs_fp,
            base_z_mm=base_z,
            fin_density_per_cm=fin_dens,
            conductivity_w_per_mk=hs_k,
            fin_height_mm=float(src.heatsink_fin_height_mm),
            base_thickness_mm=hs_base_t,
            fin_thickness_mm=src.heatsink_fin_thickness_mm,
            rho_cp_j_per_m3k=hs_rcp,
            emissivity=float(mats.emissivity),
            h_conv_w_per_m2k=src.heatsink_h_conv_w_per_m2k,
            attach_layer=attach_l,
            attach_junctions=attach_j,
            interface=ThermalInterfaceSpec(),
            direction_z=-1.0 if is_bot else 1.0,
        )
        effective_solids_3d.append(hs_spec)
        explicitly_attached_juncs.update(attach_j)

    solid_meshes_list: list[VoxelSolidMesh] = []
    if effective_solids_3d:
        remaining_budget = int(max_solid_voxels)
        if remaining_budget < 1:
            raise ValueError("max_solid_voxels must be positive.")
        seen_solid_names: set[str] = set()
        for idx_s, s_spec in enumerate(effective_solids_3d):
            if s_spec.name in seen_solid_names:
                raise ValueError(f"Duplicate 3D solid name {s_spec.name!r}.")
            seen_solid_names.add(s_spec.name)
            n_left = len(effective_solids_3d) - idx_s
            per_solid_budget = (
                min(int(s_spec.max_voxels), remaining_budget)
                if s_spec.max_voxels is not None
                else max(1, remaining_budget // n_left)
            )
            mesh_s = voxelize_solid_spec(s_spec, max_voxels=per_solid_budget)
            if mesh_s.n_cells > remaining_budget:
                raise ValueError(
                    f"Total 3D solid voxels exceed max_solid_voxels={max_solid_voxels}."
                )
            remaining_budget -= mesh_s.n_cells
            solid_meshes_list.append(mesh_s)

    # Pre-check which components have valid manifold 3D solids so we avoid
    # double-injecting power via both a 2R junction node and 3D voxels.
    effective_3d_specs: list[Solid3DThermalSpec] = list(solid_3d_specs)
    voxel_refdes_map: dict[str, int] = {}
    for s_i, s3d in enumerate(effective_3d_specs):
        if not s3d.refdes or not s3d.solids:
            continue
        if all(
            s.is_manifold and check_solid_manifold(s.vertices, s.faces)[0]
            for s in s3d.solids
        ):
            voxel_refdes_map[s3d.refdes] = s_i
    next_node, foil_rel_start, n_foil_sec = register_heat_sources_and_devices(
        heat_sources=heat_sources,
        x_arr=x_arr,
        y_arr=y_arr,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        nx=nx,
        ny=ny,
        cell_area_m2=cell_area_m2,
        layer_idx=layer_idx,
        node_id=node_id,
        a_board=a_board,
        foil=foil,
        mats=mats,
        explicitly_attached_juncs=explicitly_attached_juncs,
        effective_3d_specs=effective_3d_specs,
        voxel_refdes_map=voxel_refdes_map,
        device_power_map_w=device_power_map_w,
        junction_specs=junction_specs,
        surface_specs=surface_specs,
        junction_footprints_mm=junction_footprints_mm,
        n_grid=n_grid,
    )
    foil_base = next_node
    fragment_start: dict[int, int] = {
        i: foil_base + rel for i, rel in foil_rel_start.items()
    }
    n_total = foil_base + n_foil_sec

    def _resolve_foil_nodes(arr: np.ndarray) -> np.ndarray:
        if n_foil_sec == 0 or not np.any(arr < 0):
            return arr
        return np.where(arr < 0, foil_base + (-arr - 1), arr)

    if n_foil_sec > 0:
        junction_specs = [
            replace(
                j,
                contact_nodes=(
                    _resolve_foil_nodes(j.contact_nodes)
                    if j.contact_nodes is not None
                    else None
                ),
                board_branches=tuple(
                    replace(br, contact_nodes=_resolve_foil_nodes(br.contact_nodes))
                    for br in j.board_branches
                ),
            )
            for j in junction_specs
        ]
        surface_specs = [
            replace(s, contact_nodes=_resolve_foil_nodes(s.contact_nodes))
            for s in surface_specs
        ]

    n_solid_voxels = sum(m.n_cells for m in solid_meshes_list)
    solid_node_start = n_total
    solid_node_offsets_list: list[int] = []
    cur_solid_off = solid_node_start
    for m_s in solid_meshes_list:
        solid_node_offsets_list.append(cur_solid_off)
        cur_solid_off += m_s.n_cells
    n_total += n_solid_voxels

    u_x = node_id[:, :, :-1].ravel()
    v_x = node_id[:, :, 1:].ravel()
    kt_x1 = kt_xy[:, :, :-1].ravel()
    kt_x2 = kt_xy[:, :, 1:].ravel()
    g_x = (2.0 * kt_x1 * kt_x2 / np.maximum(kt_x1 + kt_x2, 1.0e-30)) * (dy_m / dx_m)

    u_y = node_id[:, :-1, :].ravel()
    v_y = node_id[:, 1:, :].ravel()
    kt_y1 = kt_xy[:, :-1, :].ravel()
    kt_y2 = kt_xy[:, 1:, :].ravel()
    g_y = (2.0 * kt_y1 * kt_y2 / np.maximum(kt_y1 + kt_y2, 1.0e-30)) * (dx_m / dy_m)
    del kt_x1, kt_x2, kt_y1, kt_y2, kt_xy

    cell_area_mm2 = dx_mm * dy_mm
    sec_frac_by_layer: dict[int, np.ndarray] = {}
    cap_cell_frac = (
        0.95 * np.where(a_board.ravel() > 0.0, a_board.ravel(), 0.0)
        if a_board is not None
        else np.full(ny * nx, 0.95, dtype=np.float64)
    )
    for i, graph in foil.items():
        if not len(graph.secondary_cells):
            continue
        raw_frac = np.clip(shapely.area(graph.secondary_parts) / cell_area_mm2, 0.0, 0.95)
        sum_in_cell = np.bincount(
            graph.secondary_cells, weights=raw_frac, minlength=ny * nx
        )
        c_ids = graph.secondary_cells
        over = sum_in_cell[c_ids] > cap_cell_frac[c_ids]
        if np.any(over):
            denom = np.maximum(sum_in_cell[c_ids[over]], 1.0e-30)
            raw_frac[over] *= cap_cell_frac[c_ids[over]] / denom
        sec_frac_by_layer[i] = raw_frac

    wall_u, wall_v, wall_g = [], [], []
    if n_layers >= 2:
        k_z_layer = f_cu * k_cu_arr[:, None, None] + (1.0 - f_cu) * k_diel_z_arr[:, None, None]
        t_diel_gap = np.maximum(dz_m - 0.5 * (t_cu[:-1] + t_cu[1:]), 1.0e-6)
        r_z_cell = (
            (0.5 * t_cu[:-1, None, None]) / (k_z_layer[:-1] * cell_area_m2)
            + (t_diel_gap[:, None, None]) / (k_diel_z_arr[:-1, None, None] * cell_area_m2)
            + (0.5 * t_cu[1:, None, None]) / (k_z_layer[1:] * cell_area_m2)
        )
        g_z_grid = (a_cond[None, :, :] if a_cond is not None else 1.0) / r_z_cell
        g_z_base = g_z_grid.copy()

        # Area-weighted through-plane FR4 conduction for secondary cut-cell foil islands
        # onto the adjacent layer's dielectric lattice (preserving direct secondary-to-secondary
        # branches exclusively for physical plated via barrels).
        for gap_i in range(n_layers - 1):
            la, lb = gap_i, gap_i + 1
            fa = sec_frac_by_layer.get(la)
            fb = sec_frac_by_layer.get(lb)
            if fa is None and fb is None:
                continue
            ga = foil.get(la) if fa is not None else None
            gb = foil.get(lb) if fb is not None else None
            cells_a = ga.secondary_cells if ga is not None else np.zeros(0, dtype=np.intp)
            cells_b = gb.secondary_cells if gb is not None else np.zeros(0, dtype=np.intp)
            both_cells = (
                np.intersect1d(cells_a, cells_b)
                if (len(cells_a) and len(cells_b))
                else np.zeros(0, dtype=np.intp)
            )
            if fa is not None and ga is not None and len(cells_a):
                w_a = np.where(np.isin(cells_a, both_cells), 0.5 * fa, fa) if len(both_cells) else fa
                ra, cca = np.divmod(cells_a, nx)
                if a_cond is not None:
                    w_a = w_a / np.maximum(a_cond[ra, cca], 1.0e-12)
                gb_val = w_a * g_z_base[gap_i, ra, cca]
                keep = gb_val > 0.0
                if np.any(keep):
                    np.subtract.at(g_z_grid[gap_i], (ra[keep], cca[keep]), gb_val[keep])
                    wall_u.append(fragment_start[la] + np.flatnonzero(keep))
                    wall_v.append(node_id[lb, ra[keep], cca[keep]])
                    wall_g.append(gb_val[keep])
            if fb is not None and gb is not None and len(cells_b):
                w_b = np.where(np.isin(cells_b, both_cells), 0.5 * fb, fb) if len(both_cells) else fb
                rb, ccb = np.divmod(cells_b, nx)
                if a_cond is not None:
                    w_b = w_b / np.maximum(a_cond[rb, ccb], 1.0e-12)
                gb_val = w_b * g_z_base[gap_i, rb, ccb]
                keep = gb_val > 0.0
                if np.any(keep):
                    np.subtract.at(g_z_grid[gap_i], (rb[keep], ccb[keep]), gb_val[keep])
                    wall_u.append(node_id[la, rb[keep], ccb[keep]])
                    wall_v.append(fragment_start[lb] + np.flatnonzero(keep))
                    wall_g.append(gb_val[keep])

        inv_dz_m = 1.0 / dz_m
        xe = x_arr[0] + (np.arange(nx + 1) - 0.5) * dx_mm
        ye = y_arr[0] + (np.arange(ny + 1) - 0.5) * dy_mm

        via_arcs = {}
        for via_no, raw_via in enumerate(thermal_vias):
            if via_no % 256 == 0:
                check_solver_cancelled()
            tvia = _coerce_thermal_via(raw_via)
            if not math.isfinite(tvia.drill_mm) or tvia.drill_mm <= 0.0:
                continue
            if tvia.start_layer not in layer_idx or tvia.end_layer not in layer_idx:
                continue
            i_lo = min(layer_idx[tvia.start_layer], layer_idx[tvia.end_layer])
            i_hi = max(layer_idx[tvia.start_layer], layer_idx[tvia.end_layer])
            if i_hi <= i_lo:
                continue

            drill_m = mm_to_m(tvia.drill_mm)
            a_barrel = via_barrel_area_m2(drill_m, tvia.plating_m)
            inner_r = max(0.5 * drill_m - tvia.plating_m, 0.0)
            a_inner = math.pi * inner_r * inner_r
            ka_via = float(max(tvia.count, 1)) * (
                mats.k_cu_w_per_mk * a_barrel + max(tvia.fill_k_w_per_mk, 0.0) * a_inner
            )
            vr, vc, points, length = _via_wall_samples(tvia, xe, ye)
            if a_board is not None:
                keep = a_board[vr, vc] > 0
                vr, vc, points, length = vr[keep], vc[keep], points[keep], length[keep]
            if not len(length):
                continue  # no wall intersects this analysis domain
            length_sum = float(length.sum())
            if not math.isfinite(length_sum) or length_sum <= 0.0:
                continue
            via_arcs.setdefault((i_lo, i_hi), []).append(
                (vr, vc, points, (length / length_sum) * ka_via)
            )
        for (i_lo, i_hi), arcs in via_arcs.items():
            # Group only identical physical spans. Blind and buried vias
            # never extend into the through-hole group by association.
            vr, vc, points, ka_arc = (np.concatenate(a) for a in zip(*arcs, strict=True))
            previous = None
            for i in range(i_lo, i_hi + 1):
                check_solver_cancelled()
                nodes = _via_contact_nodes(
                    node_id[i], foil.get(i), fragment_start.get(i), vr, vc, points
                )
                if previous is not None:
                    conductance = ka_arc * inv_dz_m[i - 1]
                    regular = (previous < n_grid) & (nodes < n_grid)
                    np.add.at(
                        g_z_grid[i - 1], (vr[regular], vc[regular]), conductance[regular]
                    )
                    if not regular.all():
                        wall_u.append(previous[~regular])
                        wall_v.append(nodes[~regular])
                        wall_g.append(conductance[~regular])
                previous = nodes
        del via_arcs

        u_z = node_id[:-1, :, :].ravel()
        v_z = node_id[1:, :, :].ravel()
        g_z = g_z_grid.ravel()
        del k_z_layer, r_z_cell, g_z_base
    else:
        u_z = np.zeros(0, dtype=np.int64)
        v_z = np.zeros(0, dtype=np.int64)
        g_z = np.zeros(0, dtype=np.float64)

    edge_u_parts = [u_x, u_y, u_z, *wall_u]
    edge_v_parts = [v_x, v_y, v_z, *wall_v]
    edge_g_parts = [g_x, g_y, g_z, *wall_g]
    for i, graph in foil.items():
        secondary = np.arange(
            fragment_start[i],
            fragment_start[i] + len(graph.secondary_cells),
            dtype=np.int32,
        )
        nodes = np.concatenate((node_id[i].ravel(), secondary))
        edge_u_parts.extend((nodes[graph.u], secondary))
        edge_v_parts.extend((nodes[graph.v], nodes[graph.secondary_cells]))
        edge_g_parts.extend((
            graph.width_over_pitch * (k_cu_arr[i] - k_diel_xy_arr[i]) * t_cu[i],
            graph.substrate_factor * k_diel_xy_arr[i] * (t_cu[i] + t_diel_share[i]),
        ))
    for junc in junction_specs:
        if junc.board_branches:
            for u_n, v_n, g_val in junc.internal_edges:
                edge_u_parts.append(np.array([u_n], dtype=np.int64))
                edge_v_parts.append(np.array([v_n], dtype=np.int64))
                edge_g_parts.append(np.array([g_val], dtype=np.float64))
            for br in junc.board_branches:
                n_c = len(br.cell_ids)
                edge_u_parts.append(np.full(n_c, br.src_node_idx, dtype=np.int64))
                edge_v_parts.append(br.contact_nodes)
                edge_g_parts.append(br.g_cells)
        else:
            n_c = len(junc.cell_ids)
            edge_u_parts.append(np.full(n_c, junc.node_idx, dtype=np.int64))
            edge_v_parts.append(
                junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
            )
            edge_g_parts.append(junc.g_cells)

    voxel_network: Assembled3DVoxelNetwork | None = None
    if effective_3d_specs:
        voxel_network = assemble_3d_voxel_network(
            effective_3d_specs,
            start_node_idx=n_total,
            x_coords_mm=x_arr,
            y_coords_mm=y_arr,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            layer_names=layer_names,
            layer_z_mm=layer_z_mm,
            node_id=node_id,
            board_area_fraction=a_board,
            board_surface_3d=board_surface_3d,
            contact_tol_mm=contact_tol_mm,
            max_voxels_per_solid=max_voxels_per_solid,
            max_total_voxels=max_total_voxels,
        )
        if voxel_network.n_voxels > 0:
            n_total += voxel_network.n_voxels
            if voxel_network.edge_u.size > 0:
                edge_u_parts.append(voxel_network.edge_u)
                edge_v_parts.append(voxel_network.edge_v)
                edge_g_parts.append(voxel_network.edge_g)
    bc_bundle = assemble_solid_and_boundary_couplings(
        solid_meshes_list=solid_meshes_list,
        solid_node_offsets_list=solid_node_offsets_list,
        air_gaps=air_gaps,
        board_sinks=board_sinks,
        chassis_contacts=chassis_contacts,
        board_surface_3d=board_surface_3d,
        ambient_temp_c=ambient_temp_c,
        x_arr=x_arr,
        y_arr=y_arr,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        nx=nx,
        ny=ny,
        n_layers=n_layers,
        n_total=n_total,
        cell_area_m2=cell_area_m2,
        layer_idx=layer_idx,
        layer_names=layer_names,
        layer_z_mm=layer_z_mm,
        node_id=node_id,
        a_board=a_board,
        foil=foil,
        fragment_start=fragment_start,
        sec_frac_by_layer=sec_frac_by_layer,
        junction_specs=junction_specs,
        junction_footprints_mm=junction_footprints_mm,
        voxel_network=voxel_network,
        edge_u_parts=edge_u_parts,
        edge_v_parts=edge_v_parts,
        edge_g_parts=edge_g_parts,
    )
    solid_ext_nodes_parts = bc_bundle["solid_ext_nodes_parts"]
    solid_ext_area_parts = bc_bundle["solid_ext_area_parts"]
    solid_ext_orient_parts = bc_bundle["solid_ext_orient_parts"]
    solid_ext_rhalf_parts = bc_bundle["solid_ext_rhalf_parts"]
    solid_ext_eps_parts = bc_bundle["solid_ext_eps_parts"]
    solid_ext_hov_parts = bc_bundle["solid_ext_hov_parts"]
    solid_ext_sidx_parts = bc_bundle["solid_ext_sidx_parts"]
    solid_fix_nodes_parts = bc_bundle["solid_fix_nodes_parts"]
    solid_fix_g_parts = bc_bundle["solid_fix_g_parts"]
    solid_fix_t_parts = bc_bundle["solid_fix_t_parts"]
    solid_fix_sidx_parts = bc_bundle["solid_fix_sidx_parts"]
    solid_patch_rhs_w = bc_bundle["solid_patch_rhs_w"]
    solid_heat_cap_j_per_k = bc_bundle["solid_heat_cap_j_per_k"]
    junction_solid_branches = bc_bundle["junction_solid_branches"]
    top_prim_area_m2 = bc_bundle["top_prim_area_m2"]
    bot_prim_area_m2 = bc_bundle["bot_prim_area_m2"]
    sec_top_nodes = bc_bundle["sec_top_nodes"]
    sec_top_cells = bc_bundle["sec_top_cells"]
    sec_top_area_m2 = bc_bundle["sec_top_area_m2"]
    sec_bot_nodes = bc_bundle["sec_bot_nodes"]
    sec_bot_cells = bc_bundle["sec_bot_cells"]
    sec_bot_area_m2 = bc_bundle["sec_bot_area_m2"]
    board_sink_diag = bc_bundle["board_sink_diag"]
    board_sink_rhs = bc_bundle["board_sink_rhs"]
    chassis_diag = bc_bundle["chassis_diag"]
    chassis_rhs = bc_bundle["chassis_rhs"]
    # Precompute node-wise Cu and FR4 volumes (m^3) for transient heat capacity C_th.
    a_cap_m2 = (
        a_cond * cell_area_m2
        if a_cond is not None
        else np.full((ny, nx), cell_area_m2, dtype=np.float64)
    )
    # Rasterized physical foil is already clipped to the laminate. Its
    # coverage is relative to the whole cell, including at a board edge.
    foil_area_m2 = f_cu * a_cap_m2[None, :, :]
    for i in foil:
        foil_area_m2[i] = np.minimum(f_cu[i] * cell_area_m2, a_cap_m2)
    grid_vol_cu = foil_area_m2 * t_cu[:, None, None]
    del foil_area_m2
    grid_vol_fr4 = (
        (t_cu + t_diel_share)[:, None, None] * a_cap_m2[None, :, :] - grid_vol_cu
    )
    node_vol_cu_m3 = np.zeros(n_total, dtype=np.float64)
    node_vol_fr4_m3 = np.zeros(n_total, dtype=np.float64)
    node_vol_cu_m3[:n_grid] = grid_vol_cu.ravel()
    node_vol_fr4_m3[:n_grid] = grid_vol_fr4.ravel()
    for i, sf in sec_frac_by_layer.items():
        g_i = foil[i]
        sc = g_i.secondary_cells
        prim_nodes = node_id[i].ravel()[sc]
        a_sec = sf * cell_area_m2
        v_cu_s = a_sec * t_cu[i]
        v_fr4_s = a_sec * t_diel_share[i]
        # Clamp against available primary volume per cell.
        sum_cu = np.bincount(sc, weights=v_cu_s, minlength=ny * nx)
        prim_all = node_id[i].ravel()
        avail_cu = 0.95 * node_vol_cu_m3[prim_all]
        over_cu = sum_cu[sc] > avail_cu[sc]
        if np.any(over_cu):
            v_cu_s[over_cu] *= avail_cu[sc[over_cu]] / np.maximum(sum_cu[sc[over_cu]], 1.0e-30)
        sum_fr4 = np.bincount(sc, weights=v_fr4_s, minlength=ny * nx)
        avail_fr4 = 0.95 * node_vol_fr4_m3[prim_all]
        over_fr4 = sum_fr4[sc] > avail_fr4[sc]
        if np.any(over_fr4):
            v_fr4_s[over_fr4] *= avail_fr4[sc[over_fr4]] / np.maximum(
                sum_fr4[sc[over_fr4]], 1.0e-30
            )
        s_nodes = np.arange(fragment_start[i], fragment_start[i] + len(sc), dtype=np.int64)
        np.subtract.at(node_vol_cu_m3, prim_nodes, v_cu_s)
        np.subtract.at(node_vol_fr4_m3, prim_nodes, v_fr4_s)
        node_vol_cu_m3[s_nodes] = v_cu_s
        node_vol_fr4_m3[s_nodes] = v_fr4_s

    sec_nodes_parts: list[np.ndarray] = []
    sec_layers_parts: list[np.ndarray] = []
    sec_cells_parts: list[np.ndarray] = []
    for i, graph in foil.items():
        if len(graph.secondary_cells):
            sc = graph.secondary_cells.astype(np.int64)
            sec_cells_parts.append(sc)
            sec_layers_parts.append(np.full(len(sc), i, dtype=np.int64))
            sec_nodes_parts.append(
                np.arange(fragment_start[i], fragment_start[i] + len(sc), dtype=np.int64)
            )
    sec_all_nodes = (
        np.concatenate(sec_nodes_parts) if sec_nodes_parts else np.zeros(0, dtype=np.int64)
    )
    sec_all_layers = (
        np.concatenate(sec_layers_parts) if sec_layers_parts else np.zeros(0, dtype=np.int64)
    )
    sec_all_cells = (
        np.concatenate(sec_cells_parts) if sec_cells_parts else np.zeros(0, dtype=np.int64)
    )

    # Discard cell and face work arrays before forming both directions of
    # the CSR graph. A 0.125 mm multilayer board can have millions of edges.
    del grid_vol_cu, grid_vol_fr4
    if n_total > np.iinfo(np.int32).max:
        raise ValueError("Thermal grid exceeds sparse node index range")
    all_u = np.concatenate(edge_u_parts, dtype=np.int32)
    all_v = np.concatenate(edge_v_parts, dtype=np.int32)
    all_g = np.concatenate(edge_g_parts)
    del edge_u_parts, edge_v_parts, edge_g_parts, u_x, u_y, v_x, v_y, g_x, g_y

    base_diag, off_rows, off_cols, off_vals = branch_terms(n_total, all_u, all_v, all_g)
    del all_u, all_v, all_g
    if a_board is not None:
        # Keep the rectangular indexing required by IR and the renderer.
        # Empty, disconnected rows obey ΔT=0 and exchange no heat.
        base_grid = base_diag[:n_grid].reshape(n_layers, ny, nx)
        base_grid[(a_board[None, :, :] == 0) & (base_grid == 0)] = 1.0
    diag_idx = np.arange(n_total, dtype=np.int32)

    min_sep = (
        float(min_hotspot_separation_mm)
        if min_hotspot_separation_mm is not None
        else max(2.0 * max(dx_mm, dy_mm), 1.5)
    )

    model = cls(
        layer_names=layer_names,
        layer_z_mm=layer_z_mm,
        x_coords_mm=x_arr,
        y_coords_mm=y_arr,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        ambient_temp_c=float(ambient_temp_c),
        materials=mats,
        default_board_thickness_mm=default_board_thickness_mm,
        base_diag=base_diag,
        diag_idx=diag_idx,
        off_rows=off_rows,
        off_cols=off_cols,
        off_vals=off_vals,
        top_ids=node_id[0].ravel(),
        bot_ids=node_id[-1].ravel(),
        cell_area_m2=cell_area_m2,
        device_power_map_w=device_power_map_w,
        top_n_hotspots=top_n_hotspots,
        min_hotspot_separation_mm=min_sep,
        solver=solver,
        amg_threshold=amg_threshold,
        k_diel_z_bot=float(k_diel_z_arr[0]),
        junction_specs=tuple(junction_specs),
        surface_specs=tuple(surface_specs),
        board_area_fraction=a_board,
        edge_perimeter_m=edge_perim,
        board_sink_diag=board_sink_diag,
        board_sink_rhs=board_sink_rhs,
        chassis_diag=chassis_diag,
        chassis_rhs=chassis_rhs,
        char_length_override_m=char_len_override,
        top_prim_area_m2=top_prim_area_m2,
        bot_prim_area_m2=bot_prim_area_m2,
        sec_top_nodes=sec_top_nodes,
        sec_top_cells=sec_top_cells,
        sec_top_area_m2=sec_top_area_m2,
        sec_bot_nodes=sec_bot_nodes,
        sec_bot_cells=sec_bot_cells,
        sec_bot_area_m2=sec_bot_area_m2,
        sec_all_nodes=sec_all_nodes,
        sec_all_layers=sec_all_layers,
        sec_all_cells=sec_all_cells,
        node_vol_cu_m3=node_vol_cu_m3,
        node_vol_fr4_m3=node_vol_fr4_m3,
        solid_meshes=tuple(solid_meshes_list),
        solid_node_offsets=tuple(solid_node_offsets_list),
        solid_ext_nodes=(
            np.concatenate(solid_ext_nodes_parts)
            if solid_ext_nodes_parts
            else np.zeros(0, dtype=np.int32)
        ),
        solid_ext_area_m2=(
            np.concatenate(solid_ext_area_parts)
            if solid_ext_area_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_ext_orient=(
            np.concatenate(solid_ext_orient_parts)
            if solid_ext_orient_parts
            else np.zeros(0, dtype=np.int8)
        ),
        solid_ext_r_half=(
            np.concatenate(solid_ext_rhalf_parts)
            if solid_ext_rhalf_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_ext_emissivity=(
            np.concatenate(solid_ext_eps_parts)
            if solid_ext_eps_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_ext_h_override=(
            np.concatenate(solid_ext_hov_parts)
            if solid_ext_hov_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_ext_solid_idx=(
            np.concatenate(solid_ext_sidx_parts)
            if solid_ext_sidx_parts
            else np.zeros(0, dtype=np.int32)
        ),
        solid_fixed_nodes=(
            np.concatenate(solid_fix_nodes_parts)
            if solid_fix_nodes_parts
            else np.zeros(0, dtype=np.int32)
        ),
        solid_fixed_g=(
            np.concatenate(solid_fix_g_parts)
            if solid_fix_g_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_fixed_temp_c=(
            np.concatenate(solid_fix_t_parts)
            if solid_fix_t_parts
            else np.zeros(0, dtype=np.float64)
        ),
        solid_fixed_solid_idx=(
            np.concatenate(solid_fix_sidx_parts)
            if solid_fix_sidx_parts
            else np.zeros(0, dtype=np.int32)
        ),
        solid_patch_rhs_w=solid_patch_rhs_w,
        solid_heat_cap_j_per_k=solid_heat_cap_j_per_k,
        junction_solid_branches=junction_solid_branches,
        voxel_network=voxel_network,
    )

    model._foil_parts = {
        i: (g.secondary_cells, g.secondary_parts, g.primary_parts, fragment_start[i])
        for i, g in foil.items() if len(g.secondary_cells)
    }
    return model
