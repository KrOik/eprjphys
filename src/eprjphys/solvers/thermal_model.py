"""Cached 2.5D thermal FVM operator preserving attribute layout for ThermalState memory accounting."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csr_matrix

from eprjphys.core.ir import ThermalEdgeClamp, Via
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.collision_3d import BoardSurface3D
from eprjphys.solvers.dc_ir_25d import ViaSpec, _CachedSpdFactorSolver
from eprjphys.solvers.parallel_linalg import _BuiltinSchurStencilHierarchy, _ModelStateLock
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_CONTACT_TOL_MM,
    DEFAULT_MAX_SOLID_VOXELS,
    DEFAULT_MAX_TOTAL_VOXELS,
    DEFAULT_MAX_VOXELS_PER_SOLID,
    AirGapSpec,
    Solid3DThermalSpec,
    SolidGroupRecord,
    ThermalSolid3DSpec,
    VoxelSolidMesh,
)
from eprjphys.solvers.thermal_contact_overlap import (
    _model_transaction,
    _RailFoilCoupling,
    _SurfaceDeviceSpec,
)
from eprjphys.solvers.thermal_model_assembly import build_thermal_model_from_specs
from eprjphys.solvers.thermal_model_solve import solve_spd_system, solve_with_joule_model
from eprjphys.solvers.thermal_model_transient import (
    build_node_heat_capacity,
    compute_device_self_rth,
    solve_transient_model,
)
from eprjphys.solvers.thermal_specs import (
    RHO_CP_CU_J_PER_M3K,
    RHO_CP_FR4_J_PER_M3K,
    BoardHeatSinkSpec,
    ChassisContactSpec,
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    TransientThermal25DResult,
)
from eprjphys.solvers.thermal_waveforms import _JunctionNodeSpec


class CachedThermalModel:
    """Reusable 2.5D anisotropic thermal FVM model with pre-assembled static conduction matrix.

    Precomputes in-plane copper/FR4 conductances, through-plane dielectric + thermal-via
    conductances, and rasterized component `heat_sources` ONCE. Subsequent calls to
    `solve_with_joule(joule_power_map_w)` only update the RHS and surface radiation diagonal.
    """

    def __init__(
        self,
        *,
        layer_names: tuple[str, ...],
        layer_z_mm: tuple[float, ...],
        x_coords_mm: np.ndarray,
        y_coords_mm: np.ndarray,
        dx_mm: float,
        dy_mm: float,
        ambient_temp_c: float,
        materials: ThermalMaterialProps,
        default_board_thickness_mm: float,
        base_diag: np.ndarray,
        diag_idx: np.ndarray,
        off_rows: np.ndarray,
        off_cols: np.ndarray,
        off_vals: np.ndarray,
        top_ids: np.ndarray,
        bot_ids: np.ndarray,
        cell_area_m2: float,
        device_power_map_w: np.ndarray,
        top_n_hotspots: int,
        min_hotspot_separation_mm: float,
        solver: str,
        amg_threshold: int,
        k_diel_z_bot: float | None = None,
        junction_specs: tuple[_JunctionNodeSpec, ...] = (),
        surface_specs: tuple[_SurfaceDeviceSpec, ...] = (),
        board_area_fraction: np.ndarray | None = None,
        edge_perimeter_m: np.ndarray | None = None,
        board_sink_diag: np.ndarray | None = None,
        board_sink_rhs: np.ndarray | None = None,
        chassis_diag: np.ndarray | None = None,
        chassis_rhs: np.ndarray | None = None,
        char_length_override_m: float | None = None,
        top_prim_area_m2: np.ndarray | None = None,
        bot_prim_area_m2: np.ndarray | None = None,
        sec_top_nodes: np.ndarray | None = None,
        sec_top_cells: np.ndarray | None = None,
        sec_top_area_m2: np.ndarray | None = None,
        sec_bot_nodes: np.ndarray | None = None,
        sec_bot_cells: np.ndarray | None = None,
        sec_bot_area_m2: np.ndarray | None = None,
        sec_all_nodes: np.ndarray | None = None,
        sec_all_layers: np.ndarray | None = None,
        sec_all_cells: np.ndarray | None = None,
        node_vol_cu_m3: np.ndarray | None = None,
        node_vol_fr4_m3: np.ndarray | None = None,
        solid_meshes: tuple[VoxelSolidMesh, ...] = (),
        solid_node_offsets: tuple[int, ...] = (),
        solid_ext_nodes: np.ndarray | None = None,
        solid_ext_area_m2: np.ndarray | None = None,
        solid_ext_orient: np.ndarray | None = None,
        solid_ext_r_half: np.ndarray | None = None,
        solid_ext_emissivity: np.ndarray | None = None,
        solid_ext_h_override: np.ndarray | None = None,
        solid_ext_solid_idx: np.ndarray | None = None,
        solid_ext_group_idx: np.ndarray | None = None,
        solid_fixed_nodes: np.ndarray | None = None,
        solid_fixed_g: np.ndarray | None = None,
        solid_fixed_temp_c: np.ndarray | None = None,
        solid_fixed_solid_idx: np.ndarray | None = None,
        solid_patch_rhs_w: np.ndarray | None = None,
        solid_heat_cap_j_per_k: np.ndarray | None = None,
        junction_solid_branches: Mapping[int, tuple[np.ndarray, np.ndarray]] | None = None,
        solid_group_contacts: Mapping[
            tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]
        ]
        | None = None,
        solid_3d_warnings: tuple[str, ...] = (),
    ) -> None:
        self.layer_names = layer_names
        self.layer_z_mm = layer_z_mm
        self.x_coords_mm = x_coords_mm
        self.y_coords_mm = y_coords_mm
        self.dx_mm = dx_mm
        self.dy_mm = dy_mm
        self.n_layers = len(layer_names)
        self.ny = len(y_coords_mm)
        self.nx = len(x_coords_mm)
        self.n_grid = self.n_layers * self.ny * self.nx
        self.junction_specs = junction_specs
        self.surface_specs = surface_specs
        self._n_pkg_nodes = sum(1 + len(j.internal_node_indices) for j in junction_specs)
        self._has_multi_node = any(bool(j.board_branches) for j in junction_specs)
        self.n_total = len(base_diag)  # grid, junctions, then secondary foil fragments
        self.ambient_temp_c = ambient_temp_c
        self.materials = materials
        self.default_board_thickness_mm = default_board_thickness_mm
        self.k_diel_z_bot = (
            float(k_diel_z_bot) if k_diel_z_bot is not None else materials.k_fr4_z_w_per_mk
        )
        self.base_diag = base_diag
        self.diag_idx = diag_idx
        self.off_rows = off_rows
        self.off_cols = off_cols
        self.off_vals = off_vals
        self.top_ids = top_ids
        self.bot_ids = bot_ids
        self.cell_area_m2 = cell_area_m2
        self.device_power_map_w = device_power_map_w
        self.top_n_hotspots = top_n_hotspots
        self.min_hotspot_separation_mm = min_hotspot_separation_mm
        self.solver = solver
        self.amg_threshold = amg_threshold
        self.board_area_fraction = board_area_fraction
        self.edge_perimeter_m = edge_perimeter_m
        self.board_sink_diag = board_sink_diag
        self.board_sink_rhs = board_sink_rhs
        self.chassis_diag = chassis_diag
        self.chassis_rhs = chassis_rhs
        self.char_length_override_m = char_length_override_m
        self.top_prim_area_m2 = top_prim_area_m2
        self.bot_prim_area_m2 = bot_prim_area_m2
        self.sec_top_nodes = (
            sec_top_nodes if sec_top_nodes is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_top_cells = (
            sec_top_cells if sec_top_cells is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_top_area_m2 = (
            sec_top_area_m2 if sec_top_area_m2 is not None else np.zeros(0, dtype=np.float64)
        )
        self.sec_bot_nodes = (
            sec_bot_nodes if sec_bot_nodes is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_bot_cells = (
            sec_bot_cells if sec_bot_cells is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_bot_area_m2 = (
            sec_bot_area_m2 if sec_bot_area_m2 is not None else np.zeros(0, dtype=np.float64)
        )
        self.sec_all_nodes = (
            sec_all_nodes if sec_all_nodes is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_all_layers = (
            sec_all_layers if sec_all_layers is not None else np.zeros(0, dtype=np.int64)
        )
        self.sec_all_cells = (
            sec_all_cells if sec_all_cells is not None else np.zeros(0, dtype=np.int64)
        )
        self.node_vol_cu_m3 = node_vol_cu_m3
        self.node_vol_fr4_m3 = node_vol_fr4_m3
        self.solid_meshes = solid_meshes
        self.solid_node_offsets = solid_node_offsets
        self.n_solid_voxels = sum(m.n_cells for m in solid_meshes)
        self.solid_node_start = (
            solid_node_offsets[0]
            if solid_node_offsets
            else (self.n_grid + len(self.junction_specs))
        )
        self.solid_ext_nodes = (
            solid_ext_nodes if solid_ext_nodes is not None else np.zeros(0, dtype=np.int32)
        )
        self.solid_ext_area_m2 = (
            solid_ext_area_m2 if solid_ext_area_m2 is not None else np.zeros(0, dtype=np.float64)
        )
        self.solid_ext_orient = (
            solid_ext_orient if solid_ext_orient is not None else np.zeros(0, dtype=np.int8)
        )
        self.solid_ext_r_half = (
            solid_ext_r_half if solid_ext_r_half is not None else np.zeros(0, dtype=np.float64)
        )
        self.solid_ext_emissivity = (
            solid_ext_emissivity
            if solid_ext_emissivity is not None
            else np.zeros(0, dtype=np.float64)
        )
        self.solid_ext_h_override = (
            solid_ext_h_override
            if solid_ext_h_override is not None
            else np.zeros(0, dtype=np.float64)
        )
        self.solid_ext_solid_idx = (
            solid_ext_solid_idx if solid_ext_solid_idx is not None else np.zeros(0, dtype=np.int32)
        )
        self.solid_ext_group_idx = (
            solid_ext_group_idx
            if solid_ext_group_idx is not None
            else np.full(self.solid_ext_nodes.size, -1, dtype=np.int32)
        )
        self.solid_fixed_nodes = (
            solid_fixed_nodes if solid_fixed_nodes is not None else np.zeros(0, dtype=np.int32)
        )
        self.solid_fixed_g = (
            solid_fixed_g if solid_fixed_g is not None else np.zeros(0, dtype=np.float64)
        )
        self.solid_fixed_temp_c = (
            solid_fixed_temp_c if solid_fixed_temp_c is not None else np.zeros(0, dtype=np.float64)
        )
        self.solid_fixed_solid_idx = (
            solid_fixed_solid_idx
            if solid_fixed_solid_idx is not None
            else np.zeros(0, dtype=np.int32)
        )
        self.solid_patch_rhs_w = solid_patch_rhs_w
        self.solid_heat_cap_j_per_k = solid_heat_cap_j_per_k
        self.junction_solid_branches: dict[int, tuple[np.ndarray, np.ndarray]] = (
            dict(junction_solid_branches) if junction_solid_branches is not None else {}
        )
        self.solid_group_contacts: dict[
            tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]
        ] = dict(solid_group_contacts) if solid_group_contacts is not None else {}
        self.solid_3d_warnings = tuple(solid_3d_warnings)
        self._solid_group_ports: tuple[tuple[int, int, SolidGroupRecord], ...] = tuple(
            (s_idx, g_i, rec)
            for s_idx, m_s in enumerate(solid_meshes)
            for g_i, rec in enumerate(m_s.group_records)
            if rec.is_powered or rec.power_w > 0.0
        )
        self.n_voxel_nodes = self.n_solid_voxels
        self._last_min_h_eff_w_per_m2k: float | None = None
        self._state_lock = _ModelStateLock()
        self._last_delta_t_flat: np.ndarray | None = None
        self._spd_solver = _CachedSpdFactorSolver()
        self._amg_precond: Any | None = None
        self._amg_hierarchy: Any | None = None
        self._amg_shape: tuple[int, int] | None = None
        self._lu_factor: Any | None = None
        self._lu_precond: Any | None = None
        self._lu_shape: tuple[int, int] | None = None
        self._schur_hierarchy: _BuiltinSchurStencilHierarchy | None = None
        self._schur_shape: tuple[int, int] | None = None
        if self.n_total < 50_000:
            self._spd_solver.rtol = 1e-12
        elif self.junction_specs:
            self._spd_solver.rtol = 1e-8
        else:
            self._spd_solver.rtol = 1e-6
        self._has_board_device_heat = bool(
            self.junction_specs
            or np.any(self.device_power_map_w > 0.0)
            or any(rec.power_w > 0.0 for _, _, rec in self._solid_group_ports)
        )
        # Columns are the physical unit heat ports. Raster cell IDs differ
        # from contact nodes on split foil, and are used only for display.
        group_recs = tuple(rec for _, _, rec in self._solid_group_ports)
        specs = self.junction_specs + self.surface_specs + group_recs
        self.solid_3d_prep_warnings: tuple[str, ...] = ()
        self.port_refs = tuple(d.refdes for d in specs)
        self.port_power_w = np.array([d.power_w for d in specs], dtype=float)
        rows, cols, vals = [], [], []
        n_junc_surf = len(self.junction_specs) + len(self.surface_specs)
        for i, device in enumerate(self.junction_specs + self.surface_specs):
            if isinstance(device, _JunctionNodeSpec):
                rows.append(device.node_idx)
                cols.append(i)
                vals.append(1.)
            else:
                rows.extend(device.contact_nodes)
                cols.extend([i] * len(device.contact_nodes))
                vals.extend(device.cell_weights)
        for p_offset, (s_idx, _g_i, rec) in enumerate(self._solid_group_ports):
            col_i = n_junc_surf + p_offset
            s_off = self.solid_node_offsets[s_idx]
            rows.extend((s_off + rec.local_heat_cell_ids).tolist())
            cols.extend([col_i] * len(rec.local_heat_cell_ids))
            vals.extend(rec.heat_weights.tolist())
        self.heat_injection = coo_matrix(
            (vals, (rows, cols)), shape=(self.n_total, len(specs))
        ).tocsc()
        self._port_solutions: np.ndarray | None = None
        self.thermal_resistance_matrix: np.ndarray | None = None

        # Precompute static CSR pattern once so radiation / coupled sweeps update diagonal in O(N).
        off_csr = coo_matrix(
            (off_vals, (off_rows, off_cols)),
            shape=(self.n_total, self.n_total),
        ).tocsr()
        self._off_diag_contrib = off_csr.diagonal().copy()
        marker = float(np.max(np.abs(self._off_diag_contrib), initial=0.0)) + 1.0
        eye_csr = csr_matrix(
            (
                np.full(len(diag_idx), marker, dtype=np.float64),
                diag_idx,
                np.arange(self.n_total + 1, dtype=np.int32),
            ),
            shape=(self.n_total, self.n_total),
        )
        template = (off_csr + eye_csr).tocsr()
        row_counts = np.diff(template.indptr)
        t_rows = np.repeat(np.arange(self.n_total, dtype=np.int32), row_counts)
        self._csr_diag_slots = np.flatnonzero(t_rows == template.indices)
        self._csr_indptr = template.indptr
        self._csr_indices = template.indices
        self._base_csr_data = template.data
        self._edge_clamp_cache_key: tuple[tuple[ThermalEdgeClamp, ...], float] | None = None
        self._edge_clamp_cache_value: (
            tuple[
                list[np.ndarray],
                np.ndarray,
                np.ndarray | slice,
                np.ndarray,
                tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
            ]
            | None
        ) = None

    def _get_edge_clamp_structures(
        self,
    ) -> tuple[
        list[np.ndarray],
        np.ndarray,
        np.ndarray | slice,
        np.ndarray,
        tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
    ]:
        """Lazily validate and cache static edge-clamp masks and reduced free-DOF CSR template."""
        mats = self.materials
        clamps_key = tuple(mats.edge_clamps) if mats.edge_clamps else ()
        cache_key = (clamps_key, float(self.ambient_temp_c))
        if (
            self._edge_clamp_cache_value is not None
            and self._edge_clamp_cache_key == cache_key
        ):
            return self._edge_clamp_cache_value

        clamp_ids: list[np.ndarray] = []
        fixed = np.zeros(self.n_total, bool)
        target = np.zeros(self.n_total)
        if clamps_key:
            xx, yy = np.meshgrid(self.x_coords_mm, self.y_coords_mm)
            layer_name_to_idx = {name: i for i, name in enumerate(self.layer_names)}
            n_cells = self.ny * self.nx
            for clamp in clamps_key:
                x, y = clamp.start_mm
                u, v = np.subtract(clamp.end_mm, clamp.start_mm)
                if not (u or v) or clamp.strip_width_mm <= 0:
                    raise ValueError("Invalid clamp dimensions")
                if clamp.layers is not None:
                    if not clamp.layers:
                        raise ValueError("ThermalEdgeClamp.layers cannot be empty")
                    unknown = [ln for ln in clamp.layers if ln not in layer_name_to_idx]
                    if unknown:
                        raise ValueError(f"ThermalEdgeClamp references unknown layers: {unknown!r}")
                    target_layers = tuple(layer_name_to_idx[ln] for ln in clamp.layers)
                else:
                    target_layers = tuple(range(self.n_layers))
                t = np.clip(((xx - x) * u + (yy - y) * v) / (u * u + v * v), 0, 1)
                mask = np.hypot(xx - x - t * u, yy - y - t * v) <= clamp.strip_width_mm + 1e-10
                if self.board_area_fraction is not None:
                    mask &= self.board_area_fraction > 0
                mask_flat = mask.ravel()
                cell_ids = np.flatnonzero(mask_flat)
                prim_parts = [li * n_cells + cell_ids for li in target_layers]
                if len(self.sec_all_nodes):
                    sec_mask = (
                        np.isin(self.sec_all_layers, target_layers)
                        & mask_flat[self.sec_all_cells]
                    )
                    sec_ids = self.sec_all_nodes[sec_mask]
                    if len(sec_ids):
                        prim_parts.append(sec_ids)
                ids = np.concatenate(prim_parts) if prim_parts else np.zeros(0, dtype=np.int64)
                if not len(ids) or fixed[ids].any():
                    raise ValueError("Empty or overlapping clamp strips")
                fixed[ids] = True
                target[ids] = clamp.temperature_c - self.ambient_temp_c
                clamp_ids.append(ids)

        free: np.ndarray | slice = ~fixed if clamp_ids else slice(None)
        reduced_csr_template: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None
        if clamp_ids and len(self._csr_diag_slots) == self.n_total:
            base_template = csr_matrix(
                (self._base_csr_data, self._csr_indices, self._csr_indptr),
                shape=(self.n_total, self.n_total),
                copy=False,
            )
            reduced_template = base_template[free][:, free].tocsr()
            n_free = reduced_template.shape[0]
            red_row_counts = np.diff(reduced_template.indptr)
            red_rows = np.repeat(np.arange(n_free, dtype=np.int32), red_row_counts)
            red_diag_slots = np.flatnonzero(red_rows == reduced_template.indices)
            if len(red_diag_slots) == n_free:
                reduced_csr_template = (
                    reduced_template.indptr,
                    reduced_template.indices,
                    reduced_template.data,
                    red_diag_slots,
                )

        cached = (clamp_ids, fixed, free, target, reduced_csr_template)
        self._edge_clamp_cache_key = cache_key
        self._edge_clamp_cache_value = cached
        return cached

    @_model_transaction
    def set_device_powers(self, watts: Mapping[str, float]) -> None:
        """Rebind an exclusively owned model without changing the mesh or conductances."""
        power = np.array([watts[ref] for ref in self.port_refs], dtype=float)
        if not np.all(np.isfinite(power)) or np.any(power < 0):
            raise ValueError("Invalid device power")
        self.port_power_w = power
        self.junction_specs = tuple(
            replace(d, power_w=watts[d.refdes]) for d in self.junction_specs
        )
        self.surface_specs = tuple(
            replace(d, power_w=watts[d.refdes]) for d in self.surface_specs
        )
        for _s_idx, _g_i, rec in self._solid_group_ports:
            rec.power_w = float(watts[rec.refdes])
        self.device_power_map_w.fill(0.)
        for d in self.surface_specs:
            np.add.at(self.device_power_map_w.ravel(), d.cell_ids, d.power_w * d.cell_weights)
        self.thermal_resistance_matrix = None
        self._last_converged_matrix = None

    def _build_amg(self, matrix):
        import pyamg

        # Split foil has strong in-plane paths and much weaker interlayer
        # paths. Retain more of the latter in the interpolation graph on
        # large laminates. This changes only M, never the physical A or b.
        options = {}
        if matrix.shape[0] >= 200_000 and len(self.sec_all_nodes):
            options = dict(strength=("classical", {"theta": 0.04}), max_coarse=128,
                           coarse_solver="splu")
        self._amg_hierarchy = pyamg.ruge_stuben_solver(
            matrix.tocsr(),
            presmoother=("gauss_seidel", {"sweep": "forward"}),
            postsmoother=("gauss_seidel", {"sweep": "backward"}),
            **options,
        )
        self._amg_precond = self._amg_hierarchy.aspreconditioner(cycle="V")
        self._amg_shape = matrix.shape

    def _solve_spd(
        self,
        matrix: csr_matrix,
        rhs: np.ndarray,
        *,
        x0: np.ndarray | None = None,
        rtol_override: float | None = None,
    ) -> tuple[np.ndarray, str, float]:
        return solve_spd_system(
            self,
            matrix,
            rhs,
            x0=x0,
            rtol_override=rtol_override,
        )

    @classmethod
    def from_specs(
        cls,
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
    ) -> CachedThermalModel:
        return build_thermal_model_from_specs(
            cls,
            layers=layers,
            x_coords_mm=x_coords_mm,
            y_coords_mm=y_coords_mm,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            heat_sources=heat_sources,
            thermal_vias=thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            min_hotspot_separation_mm=min_hotspot_separation_mm,
            max_grid_cells=max_grid_cells,
            solver=solver,
            amg_threshold=amg_threshold,
            board_area_fraction=board_area_fraction,
            edge_perimeter_m=edge_perimeter_m,
            board_sinks=board_sinks,
            foil_graphs=foil_graphs,
            solids_3d=solids_3d,
            air_gaps=air_gaps,
            board_surface_3d=board_surface_3d,
            max_solid_voxels=max_solid_voxels,
            solid_3d_specs=solid_3d_specs,
            contact_tol_mm=contact_tol_mm,
            max_voxels_per_solid=max_voxels_per_solid,
            max_total_voxels=max_total_voxels,
            chassis_contacts=chassis_contacts,
        )

    def bind_rail_fragments(self, rail):
        """Map electrical piece polygons to whole-board foil by overlap, never by rank."""
        src, dst = [], []
        for layer, (cells, parts, prim, start) in self._foil_parts.items():
            for cell in np.unique(cells):
                row, col = divmod(int(cell), self.nx)
                entries = rail.mesh.cut_cells.get((layer, row, col), ())
                if not entries:
                    continue
                left, right = np.searchsorted(cells, cell), np.searchsorted(cells, cell, "right")
                for node, polygon, _ in entries:
                    overlap = shapely.area(shapely.intersection(parts[left:right], polygon))
                    best = int(np.argmax(overlap))
                    if overlap[best] > prim[left].intersection(polygon).area:
                        src.append(node)
                        dst.append(start + left + best)
        return _RailFoilCoupling(self, rail, np.asarray(src, dtype=np.intp),
                                 np.asarray(dst, dtype=np.intp))

    def solve_with_joule(
        self,
        joule_power_map_w: np.ndarray | None = None,
        *,
        initial_temp_c: np.ndarray | None = None,
        rad_tol_c: float = 1.0e-3,
        rad_max_iter: int = 24,
        top_n_hotspots: int | None = None,
        _cap_over_dt: np.ndarray | None = None,
        _prev_delta_t: np.ndarray | None = None,
        _power_scale: float = 1.0,
        _port_power_w: np.ndarray | None = None,
        _initial_delta_t_full: np.ndarray | None = None,
        _refinement: bool = False,
        _feedback_update: bool = False,
        _fragment_w: np.ndarray | None = None,
    ) -> Thermal25DResult:
        return solve_with_joule_model(
            self,
            joule_power_map_w=joule_power_map_w,
            initial_temp_c=initial_temp_c,
            rad_tol_c=rad_tol_c,
            rad_max_iter=rad_max_iter,
            top_n_hotspots=top_n_hotspots,
            _cap_over_dt=_cap_over_dt,
            _prev_delta_t=_prev_delta_t,
            _power_scale=_power_scale,
            _port_power_w=_port_power_w,
            _initial_delta_t_full=_initial_delta_t_full,
            _refinement=_refinement,
            _feedback_update=_feedback_update,
            _fragment_w=_fragment_w,
        )

    def compute_device_self_rth_c_per_w(self) -> dict[str, float]:
        return compute_device_self_rth(self)

    def _build_node_heat_capacity_j_per_k(
        self,
        *,
        rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
        rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
        junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
        use_default_junction_capacitance: bool = True,
    ) -> np.ndarray:
        return build_node_heat_capacity(
            self,
            rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
            rho_cp_fr4_j_per_m3k=rho_cp_fr4_j_per_m3k,
            junction_capacitance_j_per_k=junction_capacitance_j_per_k,
            use_default_junction_capacitance=use_default_junction_capacitance,
        )

    def solve_transient(
        self,
        *,
        duration_s: float | None = None,
        dt_s: float | None = None,
        n_steps: int | None = None,
        time_points_s: Sequence[float] | np.ndarray | None = None,
        time_grid_mode: str = "uniform",
        joule_power_map_w: np.ndarray | Callable[[float], np.ndarray | None] | None = None,
        power_scale: float | Callable[[float], float] = 1.0,
        device_power_scale: (
            Mapping[str, float | Callable[[float], float]]
            | Callable[[float], Mapping[str, float]]
            | None
        ) = None,
        device_waveforms: Mapping[str, Mapping[str, Any]] | None = None,
        joule_power_scale: float | Callable[[float], float] | None = None,
        joule_ref_temp_c: np.ndarray | float | None = None,
        joule_temp_coeff_per_k: float = CU_ALPHA_20C,
        initial_temp_c: np.ndarray | float | None = None,
        initial_junction_temp_c: Mapping[str, float] | float | None = None,
        rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
        rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
        junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
        use_default_junction_capacitance: bool = True,
        rad_tol_c: float = 1.0e-3,
        rad_max_iter: int = 6,
        top_n_hotspots: int | None = None,
        record_snapshots: bool = False,
        max_snapshots: int | None = None,
    ) -> TransientThermal25DResult:
        return solve_transient_model(
            self,
            duration_s=duration_s,
            dt_s=dt_s,
            n_steps=n_steps,
            time_points_s=time_points_s,
            time_grid_mode=time_grid_mode,
            joule_power_map_w=joule_power_map_w,
            power_scale=power_scale,
            device_power_scale=device_power_scale,
            device_waveforms=device_waveforms,
            joule_power_scale=joule_power_scale,
            joule_ref_temp_c=joule_ref_temp_c,
            joule_temp_coeff_per_k=joule_temp_coeff_per_k,
            initial_temp_c=initial_temp_c,
            initial_junction_temp_c=initial_junction_temp_c,
            rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
            rho_cp_fr4_j_per_m3k=rho_cp_fr4_j_per_m3k,
            junction_capacitance_j_per_k=junction_capacitance_j_per_k,
            use_default_junction_capacitance=use_default_junction_capacitance,
            rad_tol_c=rad_tol_c,
            rad_max_iter=rad_max_iter,
            top_n_hotspots=top_n_hotspots,
            record_snapshots=record_snapshots,
            max_snapshots=max_snapshots,
        )
