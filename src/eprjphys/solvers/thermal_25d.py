"""2.5D anisotropic multi-layer PCB thermal and coupled electro-thermal FVM solver."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.dc_ir_25d import (
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    _board_layer_z_positions_mm,
    _extract_polygonal,
    _rasterize_trace_supercover,
    _solve_spd_system,
    _terminal_to_mask,
    _to_polygon_geom,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents, via_barrel_area_m2

STEFAN_BOLTZMANN: float = 5.670374419e-8  # W / (m^2 * K^4)
CELSIUS_TO_KELVIN: float = 273.15


@dataclass(frozen=True, slots=True)
class ThermalMaterialProps:
    """Anisotropic PCB material and surface boundary thermal properties."""

    k_cu_w_per_mk: float = 385.0
    k_fr4_xy_w_per_mk: float = 0.8
    k_fr4_z_w_per_mk: float = 0.3
    h_conv_top_w_per_m2k: float = 10.0
    h_conv_bottom_w_per_m2k: float = 8.0
    emissivity: float = 0.85
    include_radiation: bool = True


@dataclass(slots=True)
class ThermalLayerSpec:
    """Thermal property specification for one PCB copper/dielectric layer."""

    name: str
    copper_thickness_m: float
    copper_fill: np.ndarray | float = 0.2
    z_mm: float | None = None


@dataclass(frozen=True, slots=True)
class ThermalViaSpec:
    """Thermal or electrical via boosting local through-plane thermal conductivity."""

    x_mm: float
    y_mm: float
    drill_mm: float
    start_layer: str
    end_layer: str
    plating_m: float = 20.0e-6
    fill_k_w_per_mk: float = 0.0
    count: int = 1


@dataclass(frozen=True, slots=True)
class HeatSourceSpec:
    """Component package or localized board heat source (Watts)."""

    name: str
    layer: str
    region: Any
    power_w: float


@dataclass(frozen=True, slots=True)
class ThermalHotspot:
    """Ranked local board temperature hotspot."""

    rank: int
    layer: str
    x_mm: float
    y_mm: float
    temperature_c: float
    temp_rise_c: float
    local_power_w_per_mm2: float


@dataclass(slots=True)
class Thermal25DResult:
    """Steady-state 2.5D multi-layer PCB temperature field and diagnostics."""

    layer_names: tuple[str, ...]
    layer_z_mm: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    ambient_temp_c: float
    temperature_c: np.ndarray
    temp_rise_c: np.ndarray
    power_map_w: np.ndarray
    total_power_w: float
    peak_temp_c: float
    peak_temp_rise_c: float
    mean_temp_c: float
    hotspots: list[ThermalHotspot]
    solver_used: str
    residual_norm: float
    radiation_iterations: int

    def layer_temperature(self, layer: str) -> np.ndarray:
        return self.temperature_c[self.layer_names.index(layer)]


@dataclass(frozen=True, slots=True)
class ElectroThermalIteration:
    """Single fixed-point iteration trace entry for coupled electro-thermal convergence."""

    iteration: int
    peak_temp_c: float
    mean_temp_c: float
    max_delta_t_c: float
    joule_power_w: float
    max_ir_drop_v: float


@dataclass(slots=True)
class CoupledElectroThermal25DResult:
    """Bidirectionally coupled 2.5D DC IR-Drop + anisotropic thermal solution."""

    converged: bool
    thermal_runaway_risk: bool
    iterations: int
    ambient_temp_c: float
    peak_temp_c: float
    peak_temp_rise_c: float
    joule_power_w: float
    device_power_w: float
    total_power_w: float
    thermal_result: Thermal25DResult
    final_ir_result: DcIr25DResult
    via_check: ViaCheckReport
    trace: list[ElectroThermalIteration] = field(default_factory=list)


def linearized_radiation_h(
    surface_temp_c: np.ndarray | float,
    ambient_temp_c: float,
    emissivity: float,
) -> np.ndarray:
    """Exact secant linearized radiation coefficient h_rad (W/(m^2*K)) in Kelvin.

    Satisfies `h_rad * (T_s - T_amb) == emissivity * sigma * (T_s_K^4 - T_amb_K^4)`
    and reduces identically to `4 * emissivity * sigma * T_amb_K^3` as `T_s -> T_amb`.
    """
    t_s_k = np.asarray(surface_temp_c, dtype=np.float64) + CELSIUS_TO_KELVIN
    t_a_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN
    return emissivity * STEFAN_BOLTZMANN * (t_s_k + t_a_k) * (t_s_k * t_s_k + t_a_k * t_a_k)


def _coerce_thermal_via(item: ThermalViaSpec | ViaSpec | Via) -> ThermalViaSpec:
    if isinstance(item, ThermalViaSpec):
        return item
    if isinstance(item, (ViaSpec, Via)):
        return ThermalViaSpec(
            x_mm=float(item.x_mm),
            y_mm=float(item.y_mm),
            drill_mm=float(item.drill_mm),
            start_layer=item.start_layer,
            end_layer=item.end_layer,
            plating_m=float(item.plating_m),
            fill_k_w_per_mk=0.0,
            count=1,
        )
    raise TypeError(f"Unsupported thermal via type: {type(item)!r}")


def _extract_thermal_hotspots(
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    temperature_c: np.ndarray,
    ambient_temp_c: float,
    power_map_w: np.ndarray,
    top_n: int,
    min_separation_mm: float,
) -> list[ThermalHotspot]:
    if top_n <= 0:
        return []
    n_layers, ny, nx = temperature_c.shape
    t_flat = temperature_c.ravel()
    t_key = np.where(np.isfinite(t_flat), -np.round(t_flat, 6), np.inf)
    flat_order = np.lexsort((np.arange(t_flat.size), t_key))
    sep_sq = min_separation_mm * min_separation_mm
    cell_area_mm2 = dx_mm * dy_mm

    hotspots: list[ThermalHotspot] = []
    selected: list[tuple[int, float, float]] = []

    for flat_idx in flat_order:
        l_idx, rem = divmod(int(flat_idx), ny * nx)
        r, c = divmod(rem, nx)
        x_val = float(x_coords_mm[c])
        y_val = float(y_coords_mm[r])

        too_close = False
        for sl, sx, sy in selected:
            if sl == l_idx and ((x_val - sx) ** 2 + (y_val - sy) ** 2) < sep_sq:
                too_close = True
                break
        if too_close:
            continue

        t_val = float(temperature_c[l_idx, r, c])
        hotspots.append(
            ThermalHotspot(
                rank=len(hotspots) + 1,
                layer=layer_names[l_idx],
                x_mm=x_val,
                y_mm=y_val,
                temperature_c=t_val,
                temp_rise_c=t_val - ambient_temp_c,
                local_power_w_per_mm2=float(power_map_w[l_idx, r, c] / cell_area_mm2),
            )
        )
        selected.append((l_idx, x_val, y_val))
        if len(hotspots) >= top_n:
            break

    return hotspots


def solve_thermal_25d(
    layers: Sequence[ThermalLayerSpec],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    joule_power_map_w: np.ndarray | None = None,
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
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 8,
    initial_temp_c: np.ndarray | None = None,
) -> Thermal25DResult:
    """Solve steady-state 2.5D anisotropic PCB thermal conduction + convection/radiation."""
    if not layers:
        raise ValueError("At least one thermal layer is required.")
    if dx_mm <= 0.0 or dy_mm <= 0.0:
        raise ValueError("Grid spacing dx_mm and dy_mm must be positive.")

    mats = materials or ThermalMaterialProps()
    x_arr = np.asarray(x_coords_mm, dtype=np.float64)
    y_arr = np.asarray(y_coords_mm, dtype=np.float64)
    nx = len(x_arr)
    ny = len(y_arr)
    n_layers = len(layers)
    n_total = n_layers * ny * nx

    if n_total > max_grid_cells:
        raise ValueError(
            f"Thermal grid size {n_layers}x{ny}x{nx}={n_total} exceeds "
            f"max_grid_cells={max_grid_cells}."
        )

    layer_names = tuple(layer.name for layer in layers)
    if len(set(layer_names)) != len(layer_names):
        raise ValueError("Thermal layer names must be unique.")
    layer_idx = {name: i for i, name in enumerate(layer_names)}

    t_cu = np.array([float(layer.copper_thickness_m) for layer in layers], dtype=np.float64)
    if np.any(t_cu <= 0.0):
        raise ValueError("All layer copper thicknesses must be positive.")

    if all(layer.z_mm is not None for layer in layers):
        layer_z_mm = tuple(float(layer.z_mm) for layer in layers)  # type: ignore[arg-type]
    elif n_layers == 1:
        layer_z_mm = (0.0,)
    else:
        step = float(default_board_thickness_mm) / float(n_layers - 1)
        layer_z_mm = tuple(i * step for i in range(n_layers))

    # Build 3D copper fill fraction array in [0, 1].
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

    # Allocate dielectric slab thickness share per layer for lateral FR4 conduction.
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

    # Effective lateral thermal sheet conductance (k * t)_xy per cell (W / K).
    kt_xy = (
        f_cu * mats.k_cu_w_per_mk * t_cu[:, None, None]
        + (1.0 - f_cu) * mats.k_fr4_xy_w_per_mk * t_cu[:, None, None]
        + mats.k_fr4_xy_w_per_mk * t_diel_share[:, None, None]
    )

    # Assemble total per-cell heat source map Q (W / cell).
    power_map_w = np.zeros((n_layers, ny, nx), dtype=np.float64)
    if joule_power_map_w is not None:
        j_map = np.asarray(joule_power_map_w, dtype=np.float64)
        if j_map.shape != (n_layers, ny, nx):
            raise ValueError(
                f"joule_power_map_w shape {j_map.shape} does not match grid {(n_layers, ny, nx)}."
            )
        power_map_w += j_map

    for src in heat_sources:
        if src.layer not in layer_idx:
            raise ValueError(f"HeatSourceSpec {src.name!r} references unknown layer {src.layer!r}.")
        if src.power_w < 0.0:
            raise ValueError(f"HeatSourceSpec {src.name!r} power_w must be non-negative.")
        if src.power_w == 0.0:
            continue
        l_i = layer_idx[src.layer]
        mask = _terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
        n_cells = int(np.count_nonzero(mask))
        if n_cells == 0:
            raise ValueError(
                f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
            )
        power_map_w[l_i, mask] += float(src.power_w) / float(n_cells)

    total_power_w = float(np.sum(power_map_w))

    # Build static interior thermal conductance edges (in-plane X, Y and through-plane Z + vias).
    node_id = np.arange(n_total, dtype=np.int64).reshape((n_layers, ny, nx))

    # In-plane X edges (harmonic mean of sheet conductances).
    u_x = node_id[:, :, :-1].ravel()
    v_x = node_id[:, :, 1:].ravel()
    kt_x1 = kt_xy[:, :, :-1].ravel()
    kt_x2 = kt_xy[:, :, 1:].ravel()
    g_x = (2.0 * kt_x1 * kt_x2 / np.maximum(kt_x1 + kt_x2, 1.0e-30)) * (dy_m / dx_m)

    # In-plane Y edges (harmonic mean of sheet conductances).
    u_y = node_id[:, :-1, :].ravel()
    v_y = node_id[:, 1:, :].ravel()
    kt_y1 = kt_xy[:, :-1, :].ravel()
    kt_y2 = kt_xy[:, 1:, :].ravel()
    g_y = (2.0 * kt_y1 * kt_y2 / np.maximum(kt_y1 + kt_y2, 1.0e-30)) * (dx_m / dy_m)

    # Through-plane Z edges: series (half-Cu + FR4 dielectric + half-Cu) + parallel thermal vias.
    if n_layers >= 2:
        k_z_layer = f_cu * mats.k_cu_w_per_mk + (1.0 - f_cu) * mats.k_fr4_z_w_per_mk
        t_diel_gap = np.maximum(dz_m - 0.5 * (t_cu[:-1] + t_cu[1:]), 1.0e-6)
        r_z_cell = (
            (0.5 * t_cu[:-1, None, None]) / (k_z_layer[:-1] * cell_area_m2)
            + (t_diel_gap[:, None, None]) / (mats.k_fr4_z_w_per_mk * cell_area_m2)
            + (0.5 * t_cu[1:, None, None]) / (k_z_layer[1:] * cell_area_m2)
        )
        g_z_grid = 1.0 / r_z_cell

        for raw_via in thermal_vias:
            tvia = _coerce_thermal_via(raw_via)
            if tvia.start_layer not in layer_idx or tvia.end_layer not in layer_idx:
                continue
            i_lo = min(layer_idx[tvia.start_layer], layer_idx[tvia.end_layer])
            i_hi = max(layer_idx[tvia.start_layer], layer_idx[tvia.end_layer])
            if i_hi <= i_lo:
                continue
            c_idx = int(np.clip(np.argmin(np.abs(x_arr - tvia.x_mm)), 0, nx - 1))
            r_idx = int(np.clip(np.argmin(np.abs(y_arr - tvia.y_mm)), 0, ny - 1))

            drill_m = mm_to_m(tvia.drill_mm)
            a_barrel = via_barrel_area_m2(drill_m, tvia.plating_m)
            inner_r = max(0.5 * drill_m - tvia.plating_m, 0.0)
            a_inner = math.pi * inner_r * inner_r
            ka_via = float(max(tvia.count, 1)) * (
                mats.k_cu_w_per_mk * a_barrel + max(tvia.fill_k_w_per_mk, 0.0) * a_inner
            )
            for l_i in range(i_lo, i_hi):
                g_z_grid[l_i, r_idx, c_idx] += ka_via / dz_m[l_i]

        u_z = node_id[:-1, :, :].ravel()
        v_z = node_id[1:, :, :].ravel()
        g_z = g_z_grid.ravel()
    else:
        u_z = np.zeros(0, dtype=np.int64)
        v_z = np.zeros(0, dtype=np.int64)
        g_z = np.zeros(0, dtype=np.float64)

    all_u = np.concatenate([u_x, u_y, u_z])
    all_v = np.concatenate([v_x, v_y, v_z])
    all_g = np.concatenate([g_x, g_y, g_z])

    base_diag = np.zeros(n_total, dtype=np.float64)
    np.add.at(base_diag, all_u, all_g)
    np.add.at(base_diag, all_v, all_g)

    off_rows = np.concatenate([all_u, all_v])
    off_cols = np.concatenate([all_v, all_u])
    off_vals = np.concatenate([-all_g, -all_g])
    diag_idx = np.arange(n_total, dtype=np.int64)

    rhs = power_map_w.ravel()
    top_ids = node_id[0].ravel()
    bot_ids = node_id[-1].ravel()

    # Initialize temperature estimate for linearized surface radiation.
    if initial_temp_c is not None and np.asarray(initial_temp_c).shape == (n_layers, ny, nx):
        temp_c = np.asarray(initial_temp_c, dtype=np.float64).copy()
    else:
        temp_c = np.full((n_layers, ny, nx), float(ambient_temp_c), dtype=np.float64)

    n_rad_loops = rad_max_iter if mats.include_radiation else 1
    solver_used = "spsolve"
    residual_norm = 0.0
    rad_iters = 0

    for rad_step in range(1, n_rad_loops + 1):
        rad_iters = rad_step
        diag = base_diag.copy()

        if mats.include_radiation:
            h_rad_top = linearized_radiation_h(temp_c[0], ambient_temp_c, mats.emissivity)
            h_rad_bot = linearized_radiation_h(temp_c[-1], ambient_temp_c, mats.emissivity)
        else:
            h_rad_top = np.zeros((ny, nx), dtype=np.float64)
            h_rad_bot = np.zeros((ny, nx), dtype=np.float64)

        h_top = (mats.h_conv_top_w_per_m2k + h_rad_top) * cell_area_m2
        h_bot_surf = (mats.h_conv_bottom_w_per_m2k + h_rad_bot) * cell_area_m2

        if n_layers == 1:
            t_sub = mm_to_m(default_board_thickness_mm)
            r_sub = t_sub / (mats.k_fr4_z_w_per_mk * cell_area_m2)
            g_bot = 1.0 / (r_sub + 1.0 / np.maximum(h_bot_surf, 1.0e-30))
        else:
            g_bot = h_bot_surf

        np.add.at(diag, top_ids, h_top.ravel())
        np.add.at(diag, bot_ids, g_bot.ravel())

        mat_csr = coo_matrix(
            (
                np.concatenate([diag, off_vals]),
                (np.concatenate([diag_idx, off_rows]), np.concatenate([diag_idx, off_cols])),
            ),
            shape=(n_total, n_total),
        ).tocsr()

        delta_t_flat, solver_used, residual_norm = _solve_spd_system(
            mat_csr, rhs, solver=solver, amg_threshold=amg_threshold
        )
        next_temp_c = ambient_temp_c + delta_t_flat.reshape((n_layers, ny, nx))
        max_diff = float(np.max(np.abs(next_temp_c - temp_c)))
        temp_c = next_temp_c
        if not mats.include_radiation or max_diff <= rad_tol_c:
            break

    temp_rise_c = temp_c - float(ambient_temp_c)
    peak_temp_c = float(np.max(temp_c))
    peak_temp_rise_c = float(np.max(temp_rise_c))
    mean_temp_c = float(np.mean(temp_c))

    min_sep = (
        float(min_hotspot_separation_mm)
        if min_hotspot_separation_mm is not None
        else max(2.0 * max(dx_mm, dy_mm), 1.5)
    )
    hotspots = _extract_thermal_hotspots(
        layer_names=layer_names,
        x_coords_mm=x_arr,
        y_coords_mm=y_arr,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        temperature_c=temp_c,
        ambient_temp_c=float(ambient_temp_c),
        power_map_w=power_map_w,
        top_n=top_n_hotspots,
        min_separation_mm=min_sep,
    )

    return Thermal25DResult(
        layer_names=layer_names,
        layer_z_mm=layer_z_mm,
        x_coords_mm=x_arr,
        y_coords_mm=y_arr,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        ambient_temp_c=float(ambient_temp_c),
        temperature_c=temp_c,
        temp_rise_c=temp_rise_c,
        power_map_w=power_map_w,
        total_power_w=total_power_w,
        peak_temp_c=peak_temp_c,
        peak_temp_rise_c=peak_temp_rise_c,
        mean_temp_c=mean_temp_c,
        hotspots=hotspots,
        solver_used=solver_used,
        residual_norm=residual_norm,
        radiation_iterations=rad_iters,
    )


def solve_coupled_electro_thermal_25d(
    layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
    sources: Sequence[TerminalSpec],
    sinks: Sequence[TerminalSpec],
    vias: Sequence[ViaSpec | Via] = (),
    *,
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    heat_sources: Sequence[HeatSourceSpec] = (),
    copper_fill_override: np.ndarray | None = None,
    background_copper_fill: float = 0.15,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    damping: float = 0.7,
    tol_c: float = 1.0e-2,
    max_iter: int = 30,
    max_safe_temp_c: float = 250.0,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
) -> CoupledElectroThermal25DResult:
    """Bidirectionally couple 2.5D DC IR-Drop Joule heating and 2.5D anisotropic thermal FVM."""
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")

    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(vias) + list(thermal_vias)
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in heat_sources))

    temp_field: float | np.ndarray = float(ambient_temp_c)
    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []

    last_ir: DcIr25DResult | None = None
    last_th: Thermal25DResult | None = None
    actual_dx_mm = dx_mm
    actual_dy_mm = dy_mm
    actual_bounds = bounds_mm

    for step in range(1, max_iter + 1):
        ir_res = solve_dc_ir_25d(
            layers=layers,
            sources=sources,
            sinks=sinks,
            vias=vias,
            dx_mm=actual_dx_mm,
            dy_mm=actual_dy_mm,
            bounds_mm=actual_bounds,
            temp_c=temp_field,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen if step == 1 else False,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        # Lock grid parameters after first pass (in case auto_coarsen adjusted dx/dy).
        if step == 1:
            actual_dx_mm = ir_res.dx_mm
            actual_dy_mm = ir_res.dy_mm
            actual_bounds = (
                float(ir_res.x_coords_mm[0] - 0.5 * actual_dx_mm),
                float(ir_res.y_coords_mm[0] - 0.5 * actual_dy_mm),
                float(ir_res.x_coords_mm[-1] + 0.5 * actual_dx_mm),
                float(ir_res.y_coords_mm[-1] + 0.5 * actual_dy_mm),
            )
            temp_field = np.full_like(ir_res.voltage_v, float(ambient_temp_c), dtype=np.float64)

        if copper_fill_override is not None:
            fill_3d = np.clip(np.asarray(copper_fill_override, dtype=np.float64), 0.0, 1.0)
        else:
            fill_3d = np.where(ir_res.copper_mask, 1.0, float(background_copper_fill))

        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=fill_3d[i],
                z_mm=z_val,
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_res.layer_names,
                    ir_res.layer_thicknesses_m,
                    ir_res.layer_z_mm,
                    strict=True,
                )
            )
        ]

        th_res = solve_thermal_25d(
            layers=th_layers,
            x_coords_mm=ir_res.x_coords_mm,
            y_coords_mm=ir_res.y_coords_mm,
            dx_mm=ir_res.dx_mm,
            dy_mm=ir_res.dy_mm,
            joule_power_map_w=ir_res.joule_power_map_w,
            heat_sources=heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
            initial_temp_c=temp_field if isinstance(temp_field, np.ndarray) else None,
        )

        last_ir = ir_res
        last_th = th_res

        assert isinstance(temp_field, np.ndarray)
        raw_diff = float(np.max(np.abs(th_res.temperature_c - temp_field)))
        raw_diffs.append(raw_diff)
        peak_temps.append(th_res.peak_temp_c)

        trace.append(
            ElectroThermalIteration(
                iteration=step,
                peak_temp_c=th_res.peak_temp_c,
                mean_temp_c=th_res.mean_temp_c,
                max_delta_t_c=raw_diff,
                joule_power_w=ir_res.joule_power_w,
                max_ir_drop_v=ir_res.max_ir_drop_v,
            )
        )

        # Thermal runaway guard: absolute cap OR monotonically diverging positive-feedback steps.
        diverging = (
            len(raw_diffs) >= 4
            and raw_diffs[-1] > raw_diffs[-2] * 1.02
            and raw_diffs[-2] > raw_diffs[-3] * 1.02
            and peak_temps[-1] > peak_temps[-2] > peak_temps[-3]
        )
        if not np.isfinite(th_res.peak_temp_c) or th_res.peak_temp_c > max_safe_temp_c or diverging:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=False,
                thermal_runaway_risk=True,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if raw_diff <= tol_c:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=True,
                thermal_runaway_risk=False,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if step == 1:
            temp_field = th_res.temperature_c.copy()
        else:
            temp_field = damping * th_res.temperature_c + (1.0 - damping) * temp_field

    assert last_ir is not None and last_th is not None
    via_report = check_via_currents(last_ir.via_currents, ambient_temp_c=ambient_temp_c)
    return CoupledElectroThermal25DResult(
        converged=False,
        thermal_runaway_risk=False,
        iterations=max_iter,
        ambient_temp_c=float(ambient_temp_c),
        peak_temp_c=last_th.peak_temp_c,
        peak_temp_rise_c=last_th.peak_temp_rise_c,
        joule_power_w=last_ir.joule_power_w,
        device_power_w=device_power_w,
        total_power_w=last_ir.joule_power_w + device_power_w,
        thermal_result=last_th,
        final_ir_result=last_ir,
        via_check=via_report,
        trace=trace,
    )


def _rasterize_board_copper_fill(
    board: BoardGeometry,
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> np.ndarray:
    """Fast rasterization of ALL nets' copper per layer for board-wide thermal fill."""
    n_layers = len(layer_names)
    ny = len(y_coords_mm)
    nx = len(x_coords_mm)
    fill = np.zeros((n_layers, ny, nx), dtype=np.float64)
    layer_idx = {name: i for i, name in enumerate(layer_names)}

    polys_by_layer: list[list[Any]] = [[] for _ in range(n_layers)]
    for poly in board.polygons:
        l_i = layer_idx.get(poly.layer)
        if l_i is not None:
            g = _to_polygon_geom(poly)
            if not g.is_empty:
                polys_by_layer[l_i].append(g)

    x_origin = float(x_coords_mm[0]) - 0.5 * dx_mm
    y_origin = float(y_coords_mm[0]) - 0.5 * dy_mm
    xx, yy = np.meshgrid(x_coords_mm, y_coords_mm)

    masks = np.zeros((n_layers, ny, nx), dtype=bool)
    for l_i, geoms in enumerate(polys_by_layer):
        if geoms:
            merged = _extract_polygonal(unary_union(geoms))
            if not merged.is_empty:
                masks[l_i] |= shapely.contains_xy(merged.buffer(1.0e-9), xx, yy)

    # Rasterize traces via fast integer supercover DDA (avoids buffering tens of thousands
    # of traces into Shapely polygons on dense multi-layer boards).
    for tr in board.traces:
        l_i = layer_idx.get(tr.layer)
        if l_i is not None:
            _rasterize_trace_supercover(tr, masks[l_i], x_coords_mm, y_coords_mm, dx_mm, dy_mm)

    # Direct index-slice rasterization for pads.
    for pad in board.pads:
        l_i = layer_idx.get(pad.layer)
        if l_i is None:
            continue
        hw = 0.5 * max(pad.width_mm, 0.0)
        hh = 0.5 * max(pad.height_mm, 0.0)
        c0 = int(np.clip(math.floor((pad.x_mm - hw - x_origin) / dx_mm), 0, nx - 1))
        c1 = int(np.clip(math.floor((pad.x_mm + hw - x_origin) / dx_mm), 0, nx - 1))
        r0 = int(np.clip(math.floor((pad.y_mm - hh - y_origin) / dy_mm), 0, ny - 1))
        r1 = int(np.clip(math.floor((pad.y_mm + hh - y_origin) / dy_mm), 0, ny - 1))
        masks[l_i, r0 : r1 + 1, c0 : c1 + 1] = True

    fill[:] = masks.astype(np.float64)
    return fill


def solve_coupled_electro_thermal_from_board(
    board: BoardGeometry,
    net: str,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    *,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    extra_thermal_vias: Sequence[ThermalViaSpec] = (),
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    damping: float = 0.7,
    tol_c: float = 1.0e-2,
    max_iter: int = 30,
    max_safe_temp_c: float = 250.0,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
) -> CoupledElectroThermal25DResult:
    """Run bidirectionally coupled 2.5D electro-thermal solve directly on a BoardGeometry."""
    # Run initial cold DC IR solve to establish canonical grid & target-net masks.
    ir_cold = solve_dc_ir_from_board(
        board=board,
        net=net,
        sources=sources,
        sinks=sinks,
        source_refs=source_refs,
        sink_refs=sink_refs,
        v_source=v_source,
        total_current_a=total_current_a,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        bounds_mm=bounds_mm,
        temp_c=ambient_temp_c,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        max_grid_cells=max_grid_cells,
        auto_coarsen=auto_coarsen,
        solver=solver,
        ignore_disconnected_sinks=ignore_disconnected_sinks,
    )

    grid_bounds = (
        float(ir_cold.x_coords_mm[0] - 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[0] - 0.5 * ir_cold.dy_mm),
        float(ir_cold.x_coords_mm[-1] + 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[-1] + 0.5 * ir_cold.dy_mm),
    )

    # Thermal copper fill sees ALL nets' copper across the board + ALL board vias.
    board_fill = _rasterize_board_copper_fill(
        board,
        ir_cold.layer_names,
        ir_cold.x_coords_mm,
        ir_cold.y_coords_mm,
        ir_cold.dx_mm,
        ir_cold.dy_mm,
    )
    board_fill = np.maximum(board_fill, ir_cold.copper_mask.astype(np.float64))

    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(board.vias) + list(
        extra_thermal_vias
    )
    z_map = _board_layer_z_positions_mm(
        board, default_board_thickness_mm=default_board_thickness_mm
    )
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in heat_sources))

    temp_field = np.full_like(ir_cold.voltage_v, float(ambient_temp_c), dtype=np.float64)
    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []
    last_ir = ir_cold
    last_th: Thermal25DResult | None = None

    for step in range(1, max_iter + 1):
        ir_res = (
            ir_cold
            if step == 1
            else solve_dc_ir_from_board(
                board=board,
                net=net,
                sources=sources,
                sinks=sinks,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=v_source,
                total_current_a=total_current_a,
                dx_mm=ir_cold.dx_mm,
                dy_mm=ir_cold.dy_mm,
                bounds_mm=grid_bounds,
                temp_c=temp_field,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                auto_coarsen=False,
                solver=solver,
                ignore_disconnected_sinks=ignore_disconnected_sinks,
            )
        )

        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=board_fill[i],
                z_mm=z_map.get(name, z_val),
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_res.layer_names,
                    ir_res.layer_thicknesses_m,
                    ir_res.layer_z_mm,
                    strict=True,
                )
            )
        ]

        th_res = solve_thermal_25d(
            layers=th_layers,
            x_coords_mm=ir_res.x_coords_mm,
            y_coords_mm=ir_res.y_coords_mm,
            dx_mm=ir_res.dx_mm,
            dy_mm=ir_res.dy_mm,
            joule_power_map_w=ir_res.joule_power_map_w,
            heat_sources=heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
            initial_temp_c=temp_field,
        )

        last_ir = ir_res
        last_th = th_res
        raw_diff = float(np.max(np.abs(th_res.temperature_c - temp_field)))
        raw_diffs.append(raw_diff)
        peak_temps.append(th_res.peak_temp_c)

        trace.append(
            ElectroThermalIteration(
                iteration=step,
                peak_temp_c=th_res.peak_temp_c,
                mean_temp_c=th_res.mean_temp_c,
                max_delta_t_c=raw_diff,
                joule_power_w=ir_res.joule_power_w,
                max_ir_drop_v=ir_res.max_ir_drop_v,
            )
        )

        diverging = (
            len(raw_diffs) >= 4
            and raw_diffs[-1] > raw_diffs[-2] * 1.02
            and raw_diffs[-2] > raw_diffs[-3] * 1.02
            and peak_temps[-1] > peak_temps[-2] > peak_temps[-3]
        )
        if not np.isfinite(th_res.peak_temp_c) or th_res.peak_temp_c > max_safe_temp_c or diverging:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=False,
                thermal_runaway_risk=True,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if raw_diff <= tol_c:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=True,
                thermal_runaway_risk=False,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=ir_res.joule_power_w,
                device_power_w=device_power_w,
                total_power_w=ir_res.joule_power_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
            )

        if step == 1:
            temp_field = th_res.temperature_c.copy()
        else:
            temp_field = damping * th_res.temperature_c + (1.0 - damping) * temp_field

    assert last_th is not None
    via_report = check_via_currents(last_ir.via_currents, ambient_temp_c=ambient_temp_c)
    return CoupledElectroThermal25DResult(
        converged=False,
        thermal_runaway_risk=False,
        iterations=max_iter,
        ambient_temp_c=float(ambient_temp_c),
        peak_temp_c=last_th.peak_temp_c,
        peak_temp_rise_c=last_th.peak_temp_rise_c,
        joule_power_w=last_ir.joule_power_w,
        device_power_w=device_power_w,
        total_power_w=last_ir.joule_power_w + device_power_w,
        thermal_result=last_th,
        final_ir_result=last_ir,
        via_check=via_report,
        trace=trace,
    )
