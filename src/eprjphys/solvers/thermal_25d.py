"""2.5D anisotropic multi-layer PCB thermal and coupled electro-thermal FVM solver."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from shapely.ops import unary_union

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    _board_layer_z_positions_mm,
    _CachedSpdFactorSolver,
    _extract_polygonal,
    _rasterize_trace_supercover,
    _terminal_to_mask,
    _to_polygon_geom,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
    solve_roi_refined_ir,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents, via_barrel_area_m2

STEFAN_BOLTZMANN: float = 5.670374419e-8  # W / (m^2 * K^4)
CELSIUS_TO_KELVIN: float = 273.15
GRAVITY_M_PER_S2: float = 9.80665

ConvectionOrientation = Literal["horizontal_up", "horizontal_down", "vertical"]
_CONVECTION_ORIENTATIONS: frozenset[str] = frozenset(
    {"horizontal_up", "horizontal_down", "vertical"}
)

# Dry air at 300 K, 1 atm (Incropera Table A.4) with power-law temperature scaling fits that
# stay within ~2% of tabulated values over 250-450 K.
_AIR_NU_300K: float = 15.89e-6  # m^2 / s
_AIR_K_300K: float = 0.0263  # W / (m * K)
_AIR_PR: float = 0.707
_AIR_NU_EXP: float = 1.75
_AIR_K_EXP: float = 0.85
# Smallest temperature rise used when evaluating h so h(dT -> 0) stays finite and positive.
_MIN_CONVECTION_RISE_C: float = 0.25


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
    # Opt-in physically grounded free-air natural convection h(dT, L) evaluated per surface cell
    # from the local temperature rise (see `ipc2152_natural_convection_h`). When disabled the
    # constant `h_conv_*` coefficients above are used unchanged.
    use_temp_dependent_convection: bool = False
    # Characteristic length L (m) for the Rayleigh number. None -> plate area / perimeter of the
    # solver grid extent for horizontal boards, or grid height for vertical boards.
    convection_char_length_m: float | None = None
    # "horizontal": top surface hot-side-up, bottom surface hot-side-down.
    # "vertical": both surfaces use the vertical-plate correlation.
    convection_orientation: str = "horizontal"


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


def ipc2152_natural_convection_h(
    temp_rise_c: np.ndarray | float,
    char_length_m: float,
    orientation: ConvectionOrientation | str = "horizontal_up",
    *,
    ambient_temp_c: float = 25.0,
) -> np.ndarray:
    """Temperature-dependent free-air natural convection coefficient h (W/(m^2*K)).

    Uses classic laminar/turbulent external free-convection correlations (Incropera &
    DeWitt, 7th ed., Sec. 9.6) with dry-air properties evaluated at the film temperature
    `T_f = T_amb + dT / 2`, matching the still-air conditions of IPC-2152 test boards:

    * ``"horizontal_up"`` (hot surface facing up): ``Nu = max(0.54 Ra^1/4, 0.15 Ra^1/3)``
    * ``"horizontal_down"`` (hot surface facing down): ``Nu = 0.52 Ra^1/5``
    * ``"vertical"``: Churchill-Chu full-range ``Nu = (0.825 + 0.387 Ra^1/6 / psi)^2``

    with ``Ra = g * beta * dT * L^3 / (nu * alpha)`` and ``beta = 1 / T_f``. For horizontal
    plates ``L`` should be ``area / perimeter``; for vertical plates the plate height.
    The rise is floored at a small positive value so ``h`` stays finite as ``dT -> 0``.
    """
    if char_length_m <= 0.0 or not math.isfinite(char_length_m):
        raise ValueError("char_length_m must be a positive finite length in meters.")
    if orientation not in _CONVECTION_ORIENTATIONS:
        raise ValueError(
            f"Unsupported convection orientation {orientation!r}; expected one of "
            f"{sorted(_CONVECTION_ORIENTATIONS)}."
        )

    d_t = np.maximum(np.abs(np.asarray(temp_rise_c, dtype=np.float64)), _MIN_CONVECTION_RISE_C)
    t_film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * d_t
    t_ratio = t_film_k / 300.0
    nu = _AIR_NU_300K * t_ratio**_AIR_NU_EXP
    k_air = _AIR_K_300K * t_ratio**_AIR_K_EXP
    alpha = nu / _AIR_PR
    rayleigh = GRAVITY_M_PER_S2 * (1.0 / t_film_k) * d_t * char_length_m**3 / (nu * alpha)

    if orientation == "horizontal_up":
        nusselt = np.maximum(0.54 * rayleigh**0.25, 0.15 * rayleigh ** (1.0 / 3.0))
    elif orientation == "horizontal_down":
        nusselt = 0.52 * rayleigh**0.2
    else:
        psi = (1.0 + (0.492 / _AIR_PR) ** (9.0 / 16.0)) ** (8.0 / 27.0)
        nusselt = (0.825 + 0.387 * rayleigh ** (1.0 / 6.0) / psi) ** 2
    return np.asarray(nusselt * k_air / char_length_m, dtype=np.float64)


# IPC-2152 calibration preset: single external 1 oz trace on a 1.78 mm (0.070 in) bare
# polyimide-class test board (k ~ 0.15 W/(m*K), no copper planes) in still air, both faces
# convecting as a vertical plate with an effective boundary-layer length of 2 mm. With
# `use_temp_dependent_convection=True` this reproduces the external IPC-2152 trace chart
# (`ipc2152_approx_current_a`, internal=False) within +/-15% for 0.5-4 mm widths at
# dT = 10-30 C (see tests/test_solver_v02.py).
IPC2152_TEST_BOARD_THICKNESS_MM: float = 1.78
IPC2152_TEST_BOARD_PROPS: ThermalMaterialProps = ThermalMaterialProps(
    k_fr4_xy_w_per_mk=0.15,
    k_fr4_z_w_per_mk=0.15,
    emissivity=0.9,
    include_radiation=True,
    use_temp_dependent_convection=True,
    convection_char_length_m=2.0e-3,
    convection_orientation="vertical",
)


def _default_convection_char_length_m(
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    orientation: str,
) -> float:
    """Characteristic length from the solver grid extent (A/P horizontal, height vertical)."""
    width_m = mm_to_m(len(x_coords_mm) * dx_mm)
    height_m = mm_to_m(len(y_coords_mm) * dy_mm)
    if orientation == "vertical":
        return max(height_m, 1.0e-4)
    return max((width_m * height_m) / (2.0 * (width_m + height_m)), 1.0e-4)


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


def extract_device_heat_sources_from_board(
    board: BoardGeometry,
    *,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    default_pad_margin_mm: float = 0.5,
    default_body_size_mm: tuple[float, float] = (3.0, 3.0),
) -> list[HeatSourceSpec]:
    """Map component power dissipations (from `PowerIntent.devices` and/or `device_powers`)
    to board copper `HeatSourceSpec` regions using component pad bboxes or placements.

    `device_powers` overrides `intent.devices` when both specify the same refdes.
    Devices not found on the board or with non-positive power are skipped cleanly.
    """
    copper_layers = board.copper_layers()
    if not copper_layers:
        return []
    layer_names = tuple(layer.name for layer in copper_layers)
    layer_set = set(layer_names)
    top_layer = layer_names[0]
    bot_layer = layer_names[-1]

    # Collect merged device specs: refdes -> (power_w, preferred_layer, footprint_size_mm).
    merged: dict[str, tuple[float, str | None, tuple[float, float] | None]] = {}
    if intent is not None:
        for dev in intent.devices:
            if not isinstance(dev, DevicePowerIntent):
                continue
            if dev.dissipation_w is None or float(dev.dissipation_w) <= 0.0:
                continue
            merged[dev.refdes] = (
                float(dev.dissipation_w),
                dev.layer,
                dev.footprint_size_mm,
            )

    if device_powers:
        for ref, raw_p in device_powers.items():
            p_w = float(raw_p)
            if p_w < 0.0:
                raise ValueError(f"device_powers[{ref!r}] must be non-negative, got {p_w}.")
            if p_w == 0.0:
                merged.pop(str(ref), None)
                continue
            prev = merged.get(str(ref))
            merged[str(ref)] = (
                p_w,
                prev[1] if prev is not None else None,
                prev[2] if prev is not None else None,
            )

    if not merged:
        return []

    comp_map = {c.refdes: c for c in board.components}
    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    def _resolve_layer(refdes: str, explicit_layer: str | None) -> str:
        if explicit_layer and explicit_layer in layer_set:
            return explicit_layer
        comp = comp_map.get(refdes)
        if comp is not None and comp.layer:
            if comp.layer in layer_set:
                return comp.layer
            low = comp.layer.strip().lower()
            if "bot" in low:
                return bot_layer
            if "top" in low:
                return top_layer
        ref_pads = pads_by_ref.get(refdes, [])
        layer_counts: dict[str, int] = {}
        for pad in ref_pads:
            if pad.layer in layer_set:
                layer_counts[pad.layer] = layer_counts.get(pad.layer, 0) + 1
        if layer_counts:
            return max(layer_counts.items(), key=lambda item: (item[1], item[0]))[0]
        return top_layer

    sources: list[HeatSourceSpec] = []
    min_dim = max(float(default_pad_margin_mm), 0.25)
    def_w, def_h = float(default_body_size_mm[0]), float(default_body_size_mm[1])

    for refdes in sorted(merged):
        power_w, explicit_layer, fp_size = merged[refdes]
        comp = comp_map.get(refdes)
        ref_pads = pads_by_ref.get(refdes, [])
        if comp is None and not ref_pads:
            continue

        target_layer = _resolve_layer(refdes, explicit_layer)

        if fp_size is not None and fp_size[0] > 0.0 and fp_size[1] > 0.0:
            if comp is not None:
                cx, cy = float(comp.x_mm), float(comp.y_mm)
            else:
                cx = float(np.mean([p.x_mm for p in ref_pads]))
                cy = float(np.mean([p.y_mm for p in ref_pads]))
            region: tuple[float, float, float, float] = (
                cx,
                cy,
                float(fp_size[0]),
                float(fp_size[1]),
            )
        elif ref_pads:
            minx = min(p.x_mm - 0.5 * max(p.width_mm, 0.0) for p in ref_pads)
            maxx = max(p.x_mm + 0.5 * max(p.width_mm, 0.0) for p in ref_pads)
            miny = min(p.y_mm - 0.5 * max(p.height_mm, 0.0) for p in ref_pads)
            maxy = max(p.y_mm + 0.5 * max(p.height_mm, 0.0) for p in ref_pads)
            cx = 0.5 * (minx + maxx)
            cy = 0.5 * (miny + maxy)
            w_mm = max(maxx - minx, min_dim)
            h_mm = max(maxy - miny, min_dim)
            region = (cx, cy, w_mm, h_mm)
        else:
            assert comp is not None
            region = (float(comp.x_mm), float(comp.y_mm), def_w, def_h)

        sources.append(
            HeatSourceSpec(
                name=refdes,
                layer=target_layer,
                region=region,
                power_w=power_w,
            )
        )

    return sources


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
        self.n_total = self.n_layers * self.ny * self.nx
        self.ambient_temp_c = ambient_temp_c
        self.materials = materials
        self.default_board_thickness_mm = default_board_thickness_mm
        self.base_diag = base_diag
        self.diag_idx = diag_idx
        self.off_rows = off_rows
        self.off_cols = off_cols
        self.off_vals = off_vals
        self.mat_rows = np.concatenate([diag_idx, off_rows])
        self.mat_cols = np.concatenate([diag_idx, off_cols])
        self.top_ids = top_ids
        self.bot_ids = bot_ids
        self.cell_area_m2 = cell_area_m2
        self.device_power_map_w = device_power_map_w
        self.top_n_hotspots = top_n_hotspots
        self.min_hotspot_separation_mm = min_hotspot_separation_mm
        self.solver = solver
        self.amg_threshold = amg_threshold
        self._spd_solver = _CachedSpdFactorSolver()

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
    ) -> CachedThermalModel:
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
            f_cu * mats.k_cu_w_per_mk * t_cu[:, None, None]
            + (1.0 - f_cu) * mats.k_fr4_xy_w_per_mk * t_cu[:, None, None]
            + mats.k_fr4_xy_w_per_mk * t_diel_share[:, None, None]
        )

        device_power_map_w = np.zeros((n_layers, ny, nx), dtype=np.float64)
        for src in heat_sources:
            if src.layer not in layer_idx:
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} references unknown layer {src.layer!r}."
                )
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
            device_power_map_w[l_i, mask] += float(src.power_w) / float(n_cells)

        node_id = np.arange(n_total, dtype=np.int64).reshape((n_layers, ny, nx))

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

        min_sep = (
            float(min_hotspot_separation_mm)
            if min_hotspot_separation_mm is not None
            else max(2.0 * max(dx_mm, dy_mm), 1.5)
        )

        return cls(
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
        )

    def solve_with_joule(
        self,
        joule_power_map_w: np.ndarray | None = None,
        *,
        initial_temp_c: np.ndarray | None = None,
        rad_tol_c: float = 1.0e-3,
        rad_max_iter: int = 8,
    ) -> Thermal25DResult:
        """Solve steady-state temperature field for an updated Joule heating map."""
        power_map_w = self.device_power_map_w.copy()
        if joule_power_map_w is not None:
            j_map = np.asarray(joule_power_map_w, dtype=np.float64)
            if j_map.shape != (self.n_layers, self.ny, self.nx):
                raise ValueError(
                    f"joule_power_map_w shape {j_map.shape} does not match grid "
                    f"{(self.n_layers, self.ny, self.nx)}."
                )
            power_map_w += j_map

        total_power_w = float(np.sum(power_map_w))
        rhs = power_map_w.ravel()

        if initial_temp_c is not None and np.asarray(initial_temp_c).shape == (
            self.n_layers,
            self.ny,
            self.nx,
        ):
            temp_c = np.asarray(initial_temp_c, dtype=np.float64).copy()
        else:
            temp_c = np.full(
                (self.n_layers, self.ny, self.nx), self.ambient_temp_c, dtype=np.float64
            )

        mats = self.materials
        n_rad_loops = rad_max_iter if mats.include_radiation else 1
        temp_dep_conv = bool(mats.use_temp_dependent_convection)
        top_orient, bot_orient = "horizontal_up", "horizontal_down"
        conv_len_m = 1.0
        if temp_dep_conv:
            if mats.convection_orientation == "vertical":
                top_orient, bot_orient = "vertical", "vertical"
            elif mats.convection_orientation != "horizontal":
                raise ValueError(
                    f"Unsupported convection_orientation {mats.convection_orientation!r}; "
                    "expected 'horizontal' or 'vertical'."
                )
            conv_len_m = (
                float(mats.convection_char_length_m)
                if mats.convection_char_length_m is not None
                else _default_convection_char_length_m(
                    self.x_coords_mm,
                    self.y_coords_mm,
                    self.dx_mm,
                    self.dy_mm,
                    mats.convection_orientation,
                )
            )
            # Nonlinear h(dT) needs a fixed-point loop even without radiation (contraction ~1/4).
            n_rad_loops = max(rad_max_iter, 30)
        solver_used = "spsolve"
        residual_norm = 0.0
        rad_iters = 0
        nonlinear_bc = mats.include_radiation or temp_dep_conv

        for rad_step in range(1, n_rad_loops + 1):
            rad_iters = rad_step
            diag = self.base_diag.copy()

            if mats.include_radiation:
                h_rad_top = linearized_radiation_h(temp_c[0], self.ambient_temp_c, mats.emissivity)
                h_rad_bot = linearized_radiation_h(
                    temp_c[-1], self.ambient_temp_c, mats.emissivity
                )
            else:
                h_rad_top = np.zeros((self.ny, self.nx), dtype=np.float64)
                h_rad_bot = np.zeros((self.ny, self.nx), dtype=np.float64)

            if temp_dep_conv:
                h_conv_top: np.ndarray | float = ipc2152_natural_convection_h(
                    temp_c[0] - self.ambient_temp_c,
                    conv_len_m,
                    top_orient,
                    ambient_temp_c=self.ambient_temp_c,
                )
                h_conv_bot: np.ndarray | float = ipc2152_natural_convection_h(
                    temp_c[-1] - self.ambient_temp_c,
                    conv_len_m,
                    bot_orient,
                    ambient_temp_c=self.ambient_temp_c,
                )
            else:
                h_conv_top = mats.h_conv_top_w_per_m2k
                h_conv_bot = mats.h_conv_bottom_w_per_m2k

            h_top = (h_conv_top + h_rad_top) * self.cell_area_m2
            h_bot_surf = (h_conv_bot + h_rad_bot) * self.cell_area_m2

            if self.n_layers == 1:
                t_sub = mm_to_m(self.default_board_thickness_mm)
                r_sub = t_sub / (mats.k_fr4_z_w_per_mk * self.cell_area_m2)
                g_bot = 1.0 / (r_sub + 1.0 / np.maximum(h_bot_surf, 1.0e-30))
            else:
                g_bot = h_bot_surf

            np.add.at(diag, self.top_ids, h_top.ravel())
            np.add.at(diag, self.bot_ids, g_bot.ravel())

            mat_csr = coo_matrix(
                (np.concatenate([diag, self.off_vals]), (self.mat_rows, self.mat_cols)),
                shape=(self.n_total, self.n_total),
            ).tocsr()

            delta_t_flat, solver_used, residual_norm = self._spd_solver.solve(
                mat_csr,
                rhs,
                solver=self.solver,
                amg_threshold=self.amg_threshold,
                x0=(temp_c - self.ambient_temp_c).ravel(),
            )
            next_temp_c = self.ambient_temp_c + delta_t_flat.reshape(
                (self.n_layers, self.ny, self.nx)
            )
            max_diff = float(np.max(np.abs(next_temp_c - temp_c)))
            temp_c = next_temp_c
            if not nonlinear_bc or max_diff <= rad_tol_c:
                break

        temp_rise_c = temp_c - self.ambient_temp_c
        peak_temp_c = float(np.max(temp_c))
        peak_temp_rise_c = float(np.max(temp_rise_c))
        mean_temp_c = float(np.mean(temp_c))

        hotspots = _extract_thermal_hotspots(
            layer_names=self.layer_names,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            temperature_c=temp_c,
            ambient_temp_c=self.ambient_temp_c,
            power_map_w=power_map_w,
            top_n=self.top_n_hotspots,
            min_separation_mm=self.min_hotspot_separation_mm,
        )

        return Thermal25DResult(
            layer_names=self.layer_names,
            layer_z_mm=self.layer_z_mm,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            ambient_temp_c=self.ambient_temp_c,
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
    model = CachedThermalModel.from_specs(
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
    )
    return model.solve_with_joule(
        joule_power_map_w=joule_power_map_w,
        initial_temp_c=initial_temp_c,
        rad_tol_c=rad_tol_c,
        rad_max_iter=rad_max_iter,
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
    use_cache: bool = True,
) -> CoupledElectroThermal25DResult:
    """Bidirectionally couple 2.5D DC IR-Drop Joule heating and 2.5D anisotropic thermal FVM.

    When `use_cache=True` (default), geometry rasterization, island detection, via stencils,
    and static thermal conductance matrices are built ONCE and reused across all fixed-point
    iterations for a multi-x speedup with identical numerical results.
    """
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")

    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(vias) + list(thermal_vias)
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in heat_sources))

    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []

    last_ir: DcIr25DResult | None = None
    last_th: Thermal25DResult | None = None

    ir_model: CachedDCIRModel | None = None
    th_model: CachedThermalModel | None = None

    if use_cache:
        ir_model = CachedDCIRModel.from_specs(
            layers=layers,
            sources=sources,
            sinks=sinks,
            vias=vias,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        if copper_fill_override is not None:
            fill_3d = np.clip(np.asarray(copper_fill_override, dtype=np.float64), 0.0, 1.0)
        else:
            fill_3d = np.where(ir_model.copper_mask, 1.0, float(background_copper_fill))

        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=float(thick),
                copper_fill=fill_3d[i],
                z_mm=z_val,
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_model.layer_names,
                    ir_model.thicknesses_m,
                    ir_model.layer_z_mm,
                    strict=True,
                )
            )
        ]
        th_model = CachedThermalModel.from_specs(
            layers=th_layers,
            x_coords_mm=ir_model.x_coords_mm,
            y_coords_mm=ir_model.y_coords_mm,
            dx_mm=ir_model.dx_mm,
            dy_mm=ir_model.dy_mm,
            heat_sources=heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
        )
        temp_field: float | np.ndarray = np.full(
            ir_model.copper_mask.shape, float(ambient_temp_c), dtype=np.float64
        )
    else:
        temp_field = float(ambient_temp_c)

    actual_dx_mm = dx_mm
    actual_dy_mm = dy_mm
    actual_bounds = bounds_mm

    for step in range(1, max_iter + 1):
        if ir_model is not None and th_model is not None:
            ir_res = ir_model.solve_with_temperature(temp_field)
            th_res = th_model.solve_with_joule(
                joule_power_map_w=ir_res.joule_power_map_w,
                initial_temp_c=temp_field if isinstance(temp_field, np.ndarray) else None,
            )
        else:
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
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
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
    use_cache: bool = True,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
) -> CoupledElectroThermal25DResult:
    """Run bidirectionally coupled 2.5D electro-thermal solve directly on a BoardGeometry.

    Integrates component package heat dissipation from `intent.devices` and/or `device_powers`,
    supports per-component/pin `sink_currents` / `sink_weights`, and caches rasterized copper
    masks, via stencils, and FVM topology across fixed-point iterations (`use_cache=True`).
    """
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")

    # Pull rail defaults from intent if provided and caller left kwargs unset.
    eff_source_refs = list(source_refs)
    eff_sink_refs = list(sink_refs)
    eff_total_current = total_current_a
    eff_sink_currents = sink_currents
    eff_sink_weights = sink_weights
    if intent is not None:
        rail = intent.get_rail(net)
        if rail is not None:
            if not eff_source_refs and sources is None:
                eff_source_refs = list(rail.source_refs)
            if not eff_sink_refs and sinks is None:
                eff_sink_refs = list(rail.load_refs)
            if eff_total_current is None and rail.max_current_a is not None:
                eff_total_current = float(rail.max_current_a)
            if eff_sink_currents is None and rail.sink_currents:
                eff_sink_currents = rail.sink_currents
            if eff_sink_weights is None and rail.sink_weights:
                eff_sink_weights = rail.sink_weights

    # Merge explicit heat_sources with board-mapped device heat sources (explicit wins by name).
    explicit_names = {hs.name for hs in heat_sources}
    auto_heat_sources = [
        hs
        for hs in extract_device_heat_sources_from_board(
            board,
            intent=intent,
            device_powers=device_powers,
        )
        if hs.name not in explicit_names
    ]
    all_heat_sources: list[HeatSourceSpec] = list(heat_sources) + auto_heat_sources

    ir_model: CachedDCIRModel | None = None
    if use_cache:
        ir_model = CachedDCIRModel.from_board(
            board=board,
            net=net,
            sources=sources,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )
        ir_cold = ir_model.solve_with_temperature(temp_c=ambient_temp_c)
    else:
        ir_cold = solve_dc_ir_from_board(
            board=board,
            net=net,
            sources=sources,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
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
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in all_heat_sources))

    th_layers = [
        ThermalLayerSpec(
            name=name,
            copper_thickness_m=thick,
            copper_fill=board_fill[i],
            z_mm=z_map.get(name, z_val),
        )
        for i, (name, thick, z_val) in enumerate(
            zip(
                ir_cold.layer_names,
                ir_cold.layer_thicknesses_m,
                ir_cold.layer_z_mm,
                strict=True,
            )
        )
    ]

    th_model: CachedThermalModel | None = (
        CachedThermalModel.from_specs(
            layers=th_layers,
            x_coords_mm=ir_cold.x_coords_mm,
            y_coords_mm=ir_cold.y_coords_mm,
            dx_mm=ir_cold.dx_mm,
            dy_mm=ir_cold.dy_mm,
            heat_sources=all_heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
        )
        if use_cache
        else None
    )

    def _maybe_attach_roi(ir_final: DcIr25DResult, t_final: np.ndarray) -> None:
        if not refine_hotspots:
            return
        ir_final.roi_refinement = solve_roi_refined_ir(
            board=board,
            net=net,
            coarse_result=ir_final,
            sources=sources,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_coarse_mm=ir_final.dx_mm,
            dy_coarse_mm=ir_final.dy_mm,
            dx_fine_mm=roi_dx_mm,
            temp_c=t_final,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )

    temp_field = np.full_like(ir_cold.voltage_v, float(ambient_temp_c), dtype=np.float64)
    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []
    last_ir = ir_cold
    last_th: Thermal25DResult | None = None

    for step in range(1, max_iter + 1):
        if step == 1:
            ir_res = ir_cold
        elif ir_model is not None:
            ir_res = ir_model.solve_with_temperature(temp_c=temp_field)
        else:
            ir_res = solve_dc_ir_from_board(
                board=board,
                net=net,
                sources=sources,
                sinks=sinks,
                source_refs=eff_source_refs,
                sink_refs=eff_sink_refs,
                v_source=v_source,
                total_current_a=eff_total_current,
                sink_currents=eff_sink_currents,
                sink_weights=eff_sink_weights,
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

        if th_model is not None:
            th_res = th_model.solve_with_joule(
                joule_power_map_w=ir_res.joule_power_map_w,
                initial_temp_c=temp_field,
            )
        else:
            th_res = solve_thermal_25d(
                layers=th_layers,
                x_coords_mm=ir_res.x_coords_mm,
                y_coords_mm=ir_res.y_coords_mm,
                dx_mm=ir_res.dx_mm,
                dy_mm=ir_res.dy_mm,
                joule_power_map_w=ir_res.joule_power_map_w,
                heat_sources=all_heat_sources,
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
            _maybe_attach_roi(ir_res, th_res.temperature_c)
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
    _maybe_attach_roi(last_ir, last_th.temperature_c)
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
