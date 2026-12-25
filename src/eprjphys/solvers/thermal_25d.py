"""2.5D anisotropic multi-layer PCB thermal and coupled electro-thermal FVM solver."""

from __future__ import annotations

import math
import re
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.linalg import cg as _scipy_cg
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.dc_precheck import dc_reference
from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry, ThermalEdgeClamp, Via
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.progressive import current_progressive_tracker, emit_solver_event
from eprjphys.core.thermal_packages import get_package_template, match_package_template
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
    _terminal_to_mask,
    _to_polygon_geom,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
    solve_roi_refined_ir,
)
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig, RoiBcMode
from eprjphys.solvers.field_operator import branch_terms
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.raster_ops import (
    geometry_map,
    grid_windows,
    rasterize_ownership,
    window_cells,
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
    airflow_m_per_s: float | None = None
    airflow_side: str = "both"
    forced_h_conv_top_override_w_per_m2k: float | None = None
    forced_h_conv_bottom_override_w_per_m2k: float | None = None
    coating_top_m2k_per_w: float = 0
    coating_bottom_m2k_per_w: float = 0
    edge_clamps: Sequence[ThermalEdgeClamp] = ()
    # Opt-in 3D finite-PCB natural/forced convection correlation accounting for the diffusive
    # conduction shape-factor limit (Yovanovich) and 3D peripheral edge-plume entrainment (Ellison).
    small_board_convection: bool = False

    def __post_init__(self):
        if self.airflow_side not in {"both", "top", "bottom"}:
            raise ValueError(
                f"Unsupported airflow_side {self.airflow_side!r}; expected 'both', 'top', or 'bottom'."
            )
        for attr in ("forced_h_conv_top_override_w_per_m2k", "forced_h_conv_bottom_override_w_per_m2k"):
            val = getattr(self, attr)
            if val is not None and (not math.isfinite(val) or val <= 0.0):
                raise ValueError(f"{attr} must be a positive finite number.")
        if self.airflow_m_per_s is not None:
            if self.airflow_m_per_s < 0 or self.use_temp_dependent_convection:
                raise ValueError("Use either nonnegative forced air or natural convection")
            for side in ("top", "bottom"):
                object.__setattr__(
                    self, f"h_conv_{side}_w_per_m2k", 10 + 3.8 * self.airflow_m_per_s
                )

    def with_coatings(self, board):
        copper = board.copper_layers()
        if not copper:
            return self
        resistance = [self.coating_top_m2k_per_w, self.coating_bottom_m2k_per_w]
        for layer in board.stackup:
            if layer.kind in {"solder_mask", "silkscreen"}:
                k = layer.thermal_k_z_w_per_mk or (0.25 if layer.kind == "solder_mask" else 0.2)
                side = int(layer.index > copper[0].index)
                resistance[side] += layer.thickness_m * layer.coverage / k
        return replace(
            self, coating_top_m2k_per_w=resistance[0], coating_bottom_m2k_per_w=resistance[1]
        )


_THERMAL_MATERIAL_PROP_ALIASES: dict[str, str] = {
    "k_cu_w_per_mk": "k_cu_w_per_mk",
    "k_fr4_xy_w_per_mk": "k_fr4_xy_w_per_mk",
    "k_fr4_z_w_per_mk": "k_fr4_z_w_per_mk",
    "h_conv_top_w_per_m2k": "h_conv_top_w_per_m2k",
    "h_conv_top": "h_conv_top_w_per_m2k",
    "h_conv_bottom_w_per_m2k": "h_conv_bottom_w_per_m2k",
    "h_conv_bottom": "h_conv_bottom_w_per_m2k",
    "emissivity": "emissivity",
}


def default_thermal_material_props() -> ThermalMaterialProps:
    """Return default ThermalMaterialProps with active OTA material_props overrides applied."""
    ota_props = get_ota_domain("thermal_packages").get("material_props")
    if not ota_props:
        return ThermalMaterialProps()
    kwargs: dict[str, float] = {}
    for key, val in ota_props.items():
        target = _THERMAL_MATERIAL_PROP_ALIASES.get(key)
        if target is not None:
            kwargs[target] = float(val)
    return ThermalMaterialProps(**kwargs) if kwargs else ThermalMaterialProps()


@dataclass(slots=True)
class ThermalLayerSpec:
    """Thermal property specification for one PCB copper/dielectric layer."""

    name: str
    copper_thickness_m: float
    copper_fill: np.ndarray | float = 0.2
    z_mm: float | None = None
    k_cu_w_per_mk: float | None = None
    k_diel_xy_w_per_mk: float | None = None
    k_diel_z_w_per_mk: float | None = None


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
class BoardHeatSinkSpec:
    """External connector, pin-header, or mounting-hole Robin thermal conductance to ambient/host."""

    name: str
    region: Any
    conductance_w_per_k: float
    layer: str | None = None


@dataclass(frozen=True, slots=True)
class HeatSourceSpec:
    """Component package or localized board heat source (Watts)."""

    name: str
    layer: str
    region: Any
    power_w: float
    theta_jb_c_per_w: float | None = None
    theta_jc_c_per_w: float | None = None
    heatsink_rth_c_per_w: float | None = None
    tj_max_c: float | None = None
    body_area_mm2: float | None = None
    epad_region: Any | None = None
    theta_ja_c_per_w: float | None = None
    jesd51_footprint_coupling: bool = False
    leadframe_kt_w_per_k: float = 0.0


@dataclass(frozen=True, slots=True)
class DeviceThermalResult:
    """Per-device junction and board thermal summary (JEDEC 2R or surface model)."""

    refdes: str
    layer: str
    power_w: float
    board_temp_c: float
    junction_temp_c: float
    tj_max_c: float | None
    margin_c: float | None
    over_temp: bool
    heat_to_board_w: float
    heat_to_top_w: float
    heat_to_board_ratio: float
    model_kind: Literal["2r", "surface"]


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
    device_results: list[DeviceThermalResult] = field(default_factory=list)

    clamp_heat_w: list[float] = field(default_factory=list)
    ambient_heat_w: float = 0.0
    edge_heat_w: float = 0.0
    board_sink_heat_w: float = 0.0
    top_package_heat_w: float = 0.0
    heat_balance_error_w: float = 0.0
    boundary_converged: bool = False
    mean_h_conv_top_w_per_m2k: float = 0.0
    mean_h_conv_bottom_w_per_m2k: float = 0.0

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
    cold_dc: dict[str, Any] | None = None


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


def pcb_natural_convection_h(
    temp_rise_c: np.ndarray | float,
    char_length_m: float,
    orientation: ConvectionOrientation | str = "horizontal_up",
    *,
    ambient_temp_c: float = 25.0,
) -> np.ndarray:
    """3D finite-PCB free-air natural convection coefficient h (W/(m^2*K)).

    Combines the McAdams / Churchill-Chu boundary-layer Nusselt number with:
    1. Yovanovich (1987) 3D diffusive conduction shape-factor limit `Nu_0` so compact PCBs
       at low Rayleigh numbers (`Ra ~ 50-1000`) approach the exact stagnant-air conduction
       limit rather than zero; and
    2. Ellison small-PCB 3D peripheral edge-plume entrainment enhancement on narrow boards
       (`L_c = A/P <= 25 mm`), decaying smoothly to standard large-plate behavior as `L_c` grows.
    """
    base_h = ipc2152_natural_convection_h(
        temp_rise_c, char_length_m, orientation, ambient_temp_c=ambient_temp_c
    )
    d_t = np.maximum(np.abs(np.asarray(temp_rise_c, dtype=np.float64)), _MIN_CONVECTION_RISE_C)
    t_film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * d_t
    k_air = _AIR_K_300K * (t_film_k / 300.0) ** _AIR_K_EXP
    if orientation == "horizontal_up":
        nu0 = 1.45
        edge_boost = 1.0 + 0.25 * math.exp(-char_length_m / 0.025)
    elif orientation == "horizontal_down":
        nu0 = 1.25
        edge_boost = 1.0 + 0.30 * math.exp(-char_length_m / 0.025)
    else:
        nu0 = 0.55
        edge_boost = 1.0 + 0.15 * math.exp(-char_length_m / 0.025)
    return np.asarray(nu0 * k_air / char_length_m + edge_boost * base_h, dtype=np.float64)


def pcb_forced_convection_h(
    airflow_m_per_s: float,
    char_length_m: float,
    *,
    ambient_temp_c: float = 25.0,
) -> float:
    """Mixed Pohlhausen laminar boundary-layer + diffusive forced-air coefficient (W/(m^2*K))."""
    u = max(float(airflow_m_per_s), 0.0)
    flow_len_m = max(4.0 * float(char_length_m), 4.0e-3)
    t_ratio = (float(ambient_temp_c) + CELSIUS_TO_KELVIN + 5.0) / 300.0
    nu = _AIR_NU_300K * t_ratio**_AIR_NU_EXP
    k_air = _AIR_K_300K * t_ratio**_AIR_K_EXP
    re_l = u * flow_len_m / nu
    if re_l <= 5.0e5:
        nu_forced = 0.664 * math.sqrt(max(re_l, 0.0)) * (_AIR_PR ** (1.0 / 3.0))
    else:
        nu_forced = (0.037 * (re_l**0.8) - 871.0) * (_AIR_PR ** (1.0 / 3.0))
    h_pohl = (1.45 * k_air / max(char_length_m, 1.0e-3)) + (nu_forced * k_air / flow_len_m)
    h_mcadams = 10.0 + 3.8 * u
    h_nat_ref = float(
        pcb_natural_convection_h(10.0, max(char_length_m, 1.0e-3), "horizontal_up", ambient_temp_c=ambient_temp_c)
    )
    h_forced = max(h_pohl, h_mcadams)
    return float((h_nat_ref**3 + h_forced**3) ** (1.0 / 3.0))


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
            fill_k_w_per_mk=item.fill_k_w_per_mk,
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
    board_area_fraction: np.ndarray | None = None,
) -> list[ThermalHotspot]:
    if top_n <= 0:
        return []
    n_layers, ny, nx = temperature_c.shape
    t_flat = temperature_c.ravel()
    valid_mask = np.isfinite(temperature_c)
    if board_area_fraction is not None:
        valid_mask = valid_mask & (board_area_fraction > 0.0)[None, :, :]
    valid_flat = valid_mask.ravel()
    t_key = np.where(valid_flat, -np.round(t_flat, 6), np.inf)
    sep_sq = min_separation_mm * min_separation_mm
    cell_area_mm2 = dx_mm * dy_mm
    min_pitch = max(min(dx_mm, dy_mm), 1e-6)
    max_suppressed = int(math.ceil(math.pi * (min_separation_mm / min_pitch + 2.0) ** 2))
    k_cand = min(t_flat.size, max(2048, top_n * max_suppressed * 2))

    def _scan_order(indices_iter) -> list[ThermalHotspot]:
        found: list[ThermalHotspot] = []
        suppressed = np.zeros((n_layers, ny, nx), dtype=bool)
        sup_flat = suppressed.ravel()
        x_list = x_coords_mm.tolist()
        y_list = y_coords_mm.tolist()
        for flat_idx_raw in indices_iter:
            flat_idx = int(flat_idx_raw)
            if not valid_flat[flat_idx] or sup_flat[flat_idx]:
                continue
            l_idx, rem = divmod(flat_idx, ny * nx)
            r, c = divmod(rem, nx)
            x_val = float(x_list[c])
            y_val = float(y_list[r])

            t_val = float(temperature_c[l_idx, r, c])
            found.append(
                ThermalHotspot(
                    rank=len(found) + 1,
                    layer=layer_names[l_idx],
                    x_mm=x_val,
                    y_mm=y_val,
                    temperature_c=t_val,
                    temp_rise_c=t_val - ambient_temp_c,
                    local_power_w_per_mm2=float(power_map_w[l_idx, r, c] / cell_area_mm2),
                )
            )
            if len(found) >= top_n:
                break
            if sep_sq > 0.0:
                c_lo = bisect_left(x_list, x_val - min_separation_mm)
                c_hi = bisect_right(x_list, x_val + min_separation_mm)
                r_lo = bisect_left(y_list, y_val - min_separation_mm)
                r_hi = bisect_right(y_list, y_val + min_separation_mm)
                dx2 = (x_coords_mm[c_lo:c_hi] - x_val) ** 2
                dy2 = (y_coords_mm[r_lo:r_hi] - y_val) ** 2
                suppressed[l_idx, r_lo:r_hi, c_lo:c_hi] |= (dy2[:, None] + dx2[None, :]) < sep_sq
        return found

    if t_flat.size > k_cand * 2:
        part = np.argpartition(t_key, k_cand - 1)[:k_cand]
        cutoff = float(np.max(t_key[part]))
        strict_ids = np.flatnonzero(t_key < cutoff)
        if len(strict_ids):
            strict_sorted = strict_ids[np.argsort(t_key[strict_ids], kind="stable")]
        else:
            strict_sorted = strict_ids
        need_ties = max(0, k_cand - len(strict_sorted))
        tie_ids = np.flatnonzero(t_key == cutoff)[: max(need_ties, top_n * max_suppressed)]
        hotspots = _scan_order(np.concatenate([strict_sorted, tie_ids]))
        if len(hotspots) >= top_n:
            return hotspots

    flat_order = np.lexsort((np.arange(t_flat.size), t_key))
    return _scan_order(flat_order)


@dataclass(frozen=True, slots=True)
class _JunctionNodeSpec:
    """Internal precomputed 2R junction node coupling to the 2.5D board grid."""

    refdes: str
    layer: str
    layer_idx: int
    node_idx: int
    power_w: float
    theta_jb_c_per_w: float
    theta_jc_c_per_w: float | None
    heatsink_rth_c_per_w: float | None
    tj_max_c: float | None
    body_area_m2: float
    cell_ids: np.ndarray
    cell_weights: np.ndarray
    g_jb: float
    g_cells: np.ndarray
    case_char_length_m: float = 4.0e-3


@dataclass(frozen=True, slots=True)
class _SurfaceDeviceSpec:
    """Internal precomputed surface heat source metadata for DeviceThermalResult."""

    refdes: str
    layer: str
    layer_idx: int
    power_w: float
    theta_ja_c_per_w: float | None
    tj_max_c: float | None
    cell_ids: np.ndarray
    cell_weights: np.ndarray


_EPAD_PIN_NAMES: frozenset[str] = frozenset({"EP", "EPAD", "TAB", "PAD", "THERMAL", "GND_PAD", "0"})


def _effective_epad_pin_names() -> frozenset[str]:
    extra = get_ota_domain("thermal_packages").get("epad_pin_names")
    return _EPAD_PIN_NAMES | frozenset(extra) if extra else _EPAD_PIN_NAMES


def _detect_epad_pad(ref_pads: Sequence[Any], comp: Any | None = None) -> Any | None:
    """Detect an exposed thermal pad / tab among a component's pads, if present.

    Requires >= 5 pins so 3/4-lead packages (e.g. SOT-89, SOT-223, TO-252) keep their
    power/ground leads coupled together with the tab instead of isolating onto one pin.
    """
    if len(ref_pads) < 5:
        return None
    areas = [max(float(p.width_mm), 0.0) * max(float(p.height_mm), 0.0) for p in ref_pads]
    max_idx = int(np.argmax(areas))
    a_max = areas[max_idx]
    if a_max <= 0.0:
        return None
    other_areas = [a for i, a in enumerate(areas) if i != max_idx and a > 0.0]
    if not other_areas:
        return None
    a_med = float(np.median(other_areas))
    if a_med <= 0.0 or a_max < 2.5 * a_med:
        return None

    cand = ref_pads[max_idx]
    pin_str = str(getattr(cand, "pin", "") or "").strip().upper()
    if pin_str in _effective_epad_pin_names() or pin_str == str(len(ref_pads)):
        return cand

    # Check if the large pad sits near the component / pad-array centroid (center EPAD).
    xs = [float(p.x_mm) for p in ref_pads]
    ys = [float(p.y_mm) for p in ref_pads]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    cx = float(comp.x_mm) if comp is not None else 0.5 * (min(xs) + max(xs))
    cy = float(comp.y_mm) if comp is not None else 0.5 * (min(ys) + max(ys))
    dx_c = abs(float(cand.x_mm) - cx)
    dy_c = abs(float(cand.y_mm) - cy)
    tol_x = max(0.35 * span_x, 0.5)
    tol_y = max(0.35 * span_y, 0.5)
    if dx_c <= tol_x and dy_c <= tol_y:
        return cand
    # Also accept a prominent tab (e.g. SOT-223 / DPAK) whose area is >= 4x median lead area.
    if a_max >= 4.0 * a_med and a_max >= 0.5:
        return cand
    return None


def _lookup_package_template(
    *,
    package_family: str | None,
    footprint: str,
    pad_count: int | None,
    has_large_center_pad: bool,
) -> Any | None:
    """Resolve a JEDEC 2R package template from `eprjphys.core.thermal_packages`."""
    if package_family and package_family.strip():
        try:
            return get_package_template(package_family.strip())
        except KeyError:
            pass
    if footprint and footprint.strip():
        return match_package_template(
            footprint.strip(),
            pad_count=pad_count,
            has_large_center_pad=has_large_center_pad,
        )
    return None


def _infer_region_area_m2(region: Any, n_region_cells: int, cell_area_m2: float) -> float:
    """Infer package top body area in m^2 from region geometry or rasterized cell count."""
    if isinstance(region, tuple) and len(region) == 4:
        w_mm = float(region[2])
        h_mm = float(region[3])
        if w_mm > 0.0 and h_mm > 0.0:
            return (w_mm * h_mm) * 1.0e-6
    area_attr = getattr(region, "area", None)
    if area_attr is not None:
        area_mm2 = float(area_attr)
        if area_mm2 > 0.0:
            return area_mm2 * 1.0e-6
    return max(float(n_region_cells), 1.0) * cell_area_m2


def _extract_stackup_layer_thermal_k(
    board: BoardGeometry,
    layer_names: Sequence[str],
    materials: ThermalMaterialProps,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute per-copper-layer `(k_cu, k_diel_xy, k_diel_z)` from `board.stackup`.

    Multiple dielectric sub-layers between adjacent copper layers (or below a 1-layer
    MCPCB copper layer) are combined in parallel for in-plane `k_xy` and in series for
    through-plane `k_z`. Returns `None` entries when the stackup specifies no custom k.
    """
    ordered = board.ordered_stackup()
    if not ordered:
        return {}

    name_set = set(layer_names)
    cu_positions: list[tuple[str, int, Any]] = []
    for pos, layer in enumerate(ordered):
        if layer.kind == "copper" and layer.name in name_set:
            cu_positions.append((layer.name, pos, layer))

    if not cu_positions:
        return {}

    n_cu = len(cu_positions)

    def _combine_dielectrics(diels: Sequence[Any]) -> tuple[float | None, float | None]:
        if not diels:
            return (None, None)
        has_xy = any(
            d.thermal_k_xy_w_per_mk is not None and d.thermal_k_xy_w_per_mk > 0.0 for d in diels
        )
        has_z = any(
            d.thermal_k_z_w_per_mk is not None and d.thermal_k_z_w_per_mk > 0.0 for d in diels
        )
        if not has_xy and not has_z:
            return (None, None)
        total_t = sum(max(float(d.thickness_m), 1.0e-9) for d in diels)
        k_xy_eff: float | None = None
        k_z_eff: float | None = None
        if has_xy:
            k_xy_eff = (
                sum(
                    max(float(d.thickness_m), 1.0e-9)
                    * (
                        float(d.thermal_k_xy_w_per_mk)
                        if (d.thermal_k_xy_w_per_mk is not None and d.thermal_k_xy_w_per_mk > 0.0)
                        else materials.k_fr4_xy_w_per_mk
                    )
                    for d in diels
                )
                / total_t
            )
        if has_z:
            denom = sum(
                max(float(d.thickness_m), 1.0e-9)
                / (
                    float(d.thermal_k_z_w_per_mk)
                    if (d.thermal_k_z_w_per_mk is not None and d.thermal_k_z_w_per_mk > 0.0)
                    else materials.k_fr4_z_w_per_mk
                )
                for d in diels
            )
            k_z_eff = total_t / denom
        return (k_xy_eff, k_z_eff)

    gap_k_xy: list[float | None] = []
    gap_k_z: list[float | None] = []
    gap_t: list[float] = []

    if n_cu == 1:
        pos0 = cu_positions[0][1]
        diels = [d for d in ordered[pos0 + 1 :] if d.kind == "dielectric"]
        if not diels:
            diels = [d for d in ordered[:pos0] if d.kind == "dielectric"]
        kxy, kz = _combine_dielectrics(diels)
        gap_k_xy.append(kxy)
        gap_k_z.append(kz)
        gap_t.append(sum(max(float(d.thickness_m), 1.0e-9) for d in diels) or 1.0)
    else:
        for i in range(n_cu - 1):
            p0 = cu_positions[i][1]
            p1 = cu_positions[i + 1][1]
            diels = [d for d in ordered[p0 + 1 : p1] if d.kind == "dielectric"]
            kxy, kz = _combine_dielectrics(diels)
            gap_k_xy.append(kxy)
            gap_k_z.append(kz)
            gap_t.append(sum(max(float(d.thickness_m), 1.0e-9) for d in diels) or 1.0)

    out: dict[str, tuple[float | None, float | None, float | None]] = {}
    for i, (name, _pos, cu_layer) in enumerate(cu_positions):
        k_cu = (
            float(cu_layer.thermal_k_xy_w_per_mk)
            if (cu_layer.thermal_k_xy_w_per_mk is not None and cu_layer.thermal_k_xy_w_per_mk > 0.0)
            else None
        )
        if n_cu == 1:
            k_diel_xy = gap_k_xy[0]
            k_diel_z = gap_k_z[0]
        else:
            if i == 0:
                k_diel_xy = gap_k_xy[0]
                k_diel_z = gap_k_z[0]
            elif i == n_cu - 1:
                k_diel_xy = gap_k_xy[-1]
                k_diel_z = gap_k_z[-1]
            else:
                # Thickness-weighted average of upper and lower adjacent gaps for in-plane share.
                k_up = gap_k_xy[i - 1]
                k_dn = gap_k_xy[i]
                if k_up is None and k_dn is None:
                    k_diel_xy = None
                else:
                    ku = k_up if k_up is not None else materials.k_fr4_xy_w_per_mk
                    kd = k_dn if k_dn is not None else materials.k_fr4_xy_w_per_mk
                    k_diel_xy = (gap_t[i - 1] * ku + gap_t[i] * kd) / (gap_t[i - 1] + gap_t[i])
                k_diel_z = gap_k_z[i]
        out[name] = (k_cu, k_diel_xy, k_diel_z)
    return out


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

    Reads JEDEC 2-Resistor (2R) fields from `DevicePowerIntent` (`package_family`,
    `theta_jb_c_per_w`, `theta_jc_c_per_w`, `heatsink_rth_c_per_w`, `tj_max_c`), falls
    back to `eprjphys.core.thermal_packages.match_package_template` when a device has a
    recognizable `Component.footprint`, and auto-detects exposed thermal pads (EPAD) from
    `board.pads` for packages with `has_exposed_pad=True`.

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

    # Collect merged device specs: refdes -> (power_w, DevicePowerIntent | None).
    merged: dict[str, tuple[float, DevicePowerIntent | None]] = {}
    if intent is not None:
        for dev in intent.devices:
            if not isinstance(dev, DevicePowerIntent):
                continue
            if dev.dissipation_w is None or float(dev.dissipation_w) <= 0.0:
                continue
            merged[dev.refdes] = (float(dev.dissipation_w), dev)

    if device_powers:
        for ref, raw_p in device_powers.items():
            p_w = float(raw_p)
            if p_w < 0.0:
                raise ValueError(f"device_powers[{ref!r}] must be non-negative, got {p_w}.")
            if p_w == 0.0:
                merged.pop(str(ref), None)
                continue
            prev = merged.get(str(ref))
            merged[str(ref)] = (p_w, prev[1] if prev is not None else None)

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
        power_w, dev_intent = merged[refdes]
        comp = comp_map.get(refdes)
        ref_pads = pads_by_ref.get(refdes, [])
        if comp is None and not ref_pads:
            continue

        explicit_layer = dev_intent.layer if dev_intent is not None else None
        fp_size = dev_intent.footprint_size_mm if dev_intent is not None else None
        target_layer = _resolve_layer(refdes, explicit_layer)

        layer_pads = [p for p in ref_pads if p.layer == target_layer] or ref_pads
        epad_pad = _detect_epad_pad(layer_pads, comp)

        pkg_family = getattr(dev_intent, "package_family", None) if dev_intent is not None else None
        footprint_str = (comp.footprint_name or comp.footprint) if comp is not None else ""
        template = _lookup_package_template(
            package_family=pkg_family,
            footprint=footprint_str,
            pad_count=len(layer_pads) if layer_pads else None,
            has_large_center_pad=epad_pad is not None,
        )

        theta_jb = getattr(dev_intent, "theta_jb_c_per_w", None) if dev_intent is not None else None
        theta_jc = getattr(dev_intent, "theta_jc_c_per_w", None) if dev_intent is not None else None
        heatsink_rth = (
            getattr(dev_intent, "heatsink_rth_c_per_w", None) if dev_intent is not None else None
        )
        tj_max = getattr(dev_intent, "tj_max_c", None) if dev_intent is not None else None
        theta_ja = getattr(dev_intent, "theta_ja_c_per_w", None) if dev_intent is not None else None
        body_area_mm2: float | None = None

        if template is not None:
            if theta_jb is None:
                theta_jb = float(template.theta_jb_c_per_w)
            if theta_jc is None:
                theta_jc = float(template.theta_jc_top_c_per_w)
            if tj_max is None:
                tj_max = float(template.default_tj_max_c)
            bl_mm, bw_mm = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            h_pkg_mm = min(1.5, 0.35 * math.sqrt(max(bl_mm * bw_mm, 1.0)))
            body_area_mm2 = float(bl_mm * bw_mm + 2.0 * (bl_mm + bw_mm) * h_pkg_mm)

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
            if body_area_mm2 is None:
                body_area_mm2 = float(fp_size[0]) * float(fp_size[1])
        elif ref_pads:
            pad_xs: list[float] = []
            pad_ys: list[float] = []
            for p in ref_pads:
                c_polys = getattr(p, "copper_polygons", ()) or ()
                used_poly = False
                for cp in c_polys:
                    if cp.exterior_mm:
                        for px, py in cp.exterior_mm:
                            pad_xs.append(float(px))
                            pad_ys.append(float(py))
                        used_poly = True
                if not used_poly:
                    hw = 0.5 * max(float(p.width_mm), 0.0)
                    hh = 0.5 * max(float(p.height_mm), 0.0)
                    pad_xs.extend((float(p.x_mm) - hw, float(p.x_mm) + hw))
                    pad_ys.extend((float(p.y_mm) - hh, float(p.y_mm) + hh))
            minx, maxx = min(pad_xs), max(pad_xs)
            miny, maxy = min(pad_ys), max(pad_ys)
            if template is not None:
                b0, b1 = float(template.body_size_mm[0]), float(template.body_size_mm[1])
                b_long, b_short = max(b0, b1), min(b0, b1)
                p_cx = [float(p.x_mm) for p in ref_pads]
                p_cy = [float(p.y_mm) for p in ref_pads]
                if (max(p_cx) - min(p_cx)) >= (max(p_cy) - min(p_cy)):
                    bw, bh = b_long, b_short
                else:
                    bw, bh = b_short, b_long
                bcx = float(comp.x_mm) if comp is not None else 0.5 * (minx + maxx)
                bcy = float(comp.y_mm) if comp is not None else 0.5 * (miny + maxy)
                if abs(bcx - 0.5 * (minx + maxx)) <= max(bw, maxx - minx) and abs(
                    bcy - 0.5 * (miny + maxy)
                ) <= max(bh, maxy - miny):
                    minx = min(minx, bcx - 0.5 * bw)
                    maxx = max(maxx, bcx + 0.5 * bw)
                    miny = min(miny, bcy - 0.5 * bh)
                    maxy = max(maxy, bcy + 0.5 * bh)
            cx = 0.5 * (minx + maxx)
            cy = 0.5 * (miny + maxy)
            w_mm = max(maxx - minx, min_dim)
            h_mm = max(maxy - miny, min_dim)
            region = (cx, cy, w_mm, h_mm)
        elif template is not None:
            assert comp is not None
            bw, bh = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            region = (float(comp.x_mm), float(comp.y_mm), bw, bh)
        else:
            assert comp is not None
            region = (float(comp.x_mm), float(comp.y_mm), def_w, def_h)

        epad_region: tuple[float, float, float, float] | None = None
        if epad_pad is not None and template is not None and template.has_exposed_pad:
            epad_w = max(float(epad_pad.width_mm), 0.1)
            epad_h = max(float(epad_pad.height_mm), 0.1)
            epad_region = (float(epad_pad.x_mm), float(epad_pad.y_mm), epad_w, epad_h)

        sources.append(
            HeatSourceSpec(
                name=refdes,
                layer=target_layer,
                region=region,
                power_w=power_w,
                theta_jb_c_per_w=float(theta_jb) if theta_jb is not None else None,
                theta_jc_c_per_w=float(theta_jc) if theta_jc is not None else None,
                heatsink_rth_c_per_w=float(heatsink_rth) if heatsink_rth is not None else None,
                tj_max_c=float(tj_max) if tj_max is not None else None,
                body_area_mm2=body_area_mm2,
                epad_region=epad_region,
                theta_ja_c_per_w=float(theta_ja) if theta_ja is not None else None,
                jesd51_footprint_coupling=theta_jb is not None,
                leadframe_kt_w_per_k=0.011 if template is not None else 0.0,
            )
        )

    return sources


def _box_overlap_area_mm2(
    cx_mm: float,
    cy_mm: float,
    w_mm: float,
    h_mm: float,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> np.ndarray:
    """Exact 2D overlap area (mm^2) of axis-aligned box `(cx, cy, w, h)` with every grid cell."""
    x0 = cx_mm - 0.5 * w_mm
    x1 = cx_mm + 0.5 * w_mm
    y0 = cy_mm - 0.5 * h_mm
    y1 = cy_mm + 0.5 * h_mm
    ox = np.maximum(
        0.0,
        np.minimum(x_coords_mm + 0.5 * dx_mm, x1) - np.maximum(x_coords_mm - 0.5 * dx_mm, x0),
    )
    oy = np.maximum(
        0.0,
        np.minimum(y_coords_mm + 0.5 * dy_mm, y1) - np.maximum(y_coords_mm - 0.5 * dy_mm, y0),
    )
    return oy[:, None] * ox[None, :]


_MIN_POINT_SOURCE_PAD_MM: float = 1.0
_PSI_JB_FROM_THETA_JA_RATIO: float = 0.35


def _normalize_overlap_area(
    area: np.ndarray,
    board_area_fraction: np.ndarray | None,
) -> np.ndarray:
    tot = float(area.sum())
    if tot <= 0.0:
        return np.zeros_like(area, dtype=np.float64)
    if board_area_fraction is not None:
        masked = area * board_area_fraction
        m_tot = float(masked.sum())
        if m_tot > 0.0:
            return masked / m_tot
    return area / tot


def _region_overlap_weights(
    region: Any,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    board_area_fraction: np.ndarray | None = None,
) -> np.ndarray:
    """Normalized 2D cell-overlap weights (`sum == 1.0`) eliminating `2*dx` cliffs and point singularities."""
    if (
        isinstance(region, tuple)
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, w, h = (float(v) for v in region)
        eff_w = w if w > 0.0 else _MIN_POINT_SOURCE_PAD_MM
        eff_h = h if h > 0.0 else _MIN_POINT_SOURCE_PAD_MM
        area = _box_overlap_area_mm2(cx, cy, eff_w, eff_h, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        return _normalize_overlap_area(area, board_area_fraction)

    if (
        isinstance(region, tuple)
        and len(region) == 2
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy = float(region[0]), float(region[1])
        area = _box_overlap_area_mm2(
            cx,
            cy,
            _MIN_POINT_SOURCE_PAD_MM,
            _MIN_POINT_SOURCE_PAD_MM,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
        )
        return _normalize_overlap_area(area, board_area_fraction)

    if isinstance(region, BaseGeometry) and not region.is_empty:
        if float(region.area) > 0.0:
            minx, miny, maxx, maxy = (float(v) for v in region.bounds)
            x_lo = x_coords_mm - 0.5 * dx_mm
            x_hi = x_coords_mm + 0.5 * dx_mm
            y_lo = y_coords_mm - 0.5 * dy_mm
            y_hi = y_coords_mm + 0.5 * dy_mm
            cols = np.flatnonzero((x_hi > minx) & (x_lo < maxx))
            rows = np.flatnonzero((y_hi > miny) & (y_lo < maxy))
            area = np.zeros((len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
            if len(rows) > 0 and len(cols) > 0:
                rr, cc = np.meshgrid(rows, cols, indexing="ij")
                boxes = shapely.box(
                    x_lo[cc].ravel(),
                    y_lo[rr].ravel(),
                    x_hi[cc].ravel(),
                    y_hi[rr].ravel(),
                )
                inter = shapely.area(shapely.intersection(boxes, region))
                area[rr.ravel(), cc.ravel()] = inter
                if float(area.sum()) > 0.0:
                    return _normalize_overlap_area(area, board_area_fraction)
        else:
            c_pt = region.centroid
            area = _box_overlap_area_mm2(
                float(c_pt.x),
                float(c_pt.y),
                _MIN_POINT_SOURCE_PAD_MM,
                _MIN_POINT_SOURCE_PAD_MM,
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
            )
            return _normalize_overlap_area(area, board_area_fraction)

    mask = _terminal_to_mask(region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
    if not np.any(mask):
        return np.zeros((len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
    return _normalize_overlap_area(mask.astype(np.float64), board_area_fraction)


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
        char_length_override_m: float | None = None,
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
        self.n_total = self.n_grid + len(junction_specs)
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
        self.board_area_fraction = board_area_fraction
        self.edge_perimeter_m = edge_perimeter_m
        self.board_sink_diag = board_sink_diag
        self.char_length_override_m = char_length_override_m
        self._spd_solver = _CachedSpdFactorSolver()
        self._amg_precond: Any | None = None
        self._amg_shape: tuple[int, int] | None = None
        if self.n_total < 50_000:
            self._spd_solver.rtol = 1e-12
        elif self.junction_specs:
            self._spd_solver.rtol = 1e-10
        else:
            self._spd_solver.rtol = 1e-6
        self._has_board_device_heat = bool(
            self.junction_specs or np.any(self.device_power_map_w > 0.0)
        )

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
        self._base_csr_data = template.data.copy()

    def _solve_spd(
        self,
        matrix: csr_matrix,
        rhs: np.ndarray,
        *,
        x0: np.ndarray | None = None,
    ) -> tuple[np.ndarray, str, float]:
        """Solve SPD thermal linear system, caching the AMG V-cycle preconditioner across solves."""
        n = int(matrix.shape[0])
        use_amg = self.solver in {"auto", "pyamg"} and n >= self.amg_threshold and n > 0
        if use_amg:
            rhs_arr = np.asarray(rhs, dtype=np.float64)
            rhs_norm = float(np.linalg.norm(rhs_arr))
            if rhs_norm == 0.0:
                return np.zeros(n, dtype=np.float64), "pyamg", 0.0
            try:
                import pyamg  # type: ignore[import-untyped]
            except ImportError:
                pyamg = None
            if pyamg is not None:
                rtol = float(self._spd_solver.rtol)
                rebuilt = False
                if self._amg_precond is None or self._amg_shape != matrix.shape:
                    ml = pyamg.smoothed_aggregation_solver(matrix.tocsr())
                    self._amg_precond = ml.aspreconditioner(cycle="V")
                    self._amg_shape = matrix.shape
                    rebuilt = True
                sol, info = _scipy_cg(
                    matrix,
                    rhs_arr,
                    x0=x0,
                    M=self._amg_precond,
                    rtol=rtol,
                    atol=0.0,
                    maxiter=120,
                )
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                acceptable = (info == 0) and (
                    res_norm <= max(1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12))
                )
                if not acceptable and not rebuilt:
                    ml = pyamg.smoothed_aggregation_solver(matrix.tocsr())
                    self._amg_precond = ml.aspreconditioner(cycle="V")
                    self._amg_shape = matrix.shape
                    sol, info = _scipy_cg(
                        matrix,
                        rhs_arr,
                        x0=sol if np.all(np.isfinite(sol)) else x0,
                        M=self._amg_precond,
                        rtol=rtol,
                        atol=0.0,
                        maxiter=250,
                    )
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    acceptable = (info == 0) and np.all(np.isfinite(sol))
                if acceptable and np.all(np.isfinite(sol)):
                    return np.asarray(sol, dtype=np.float64), "pyamg", res_norm
        return self._spd_solver.solve(
            matrix,
            rhs,
            solver=self.solver,
            amg_threshold=self.amg_threshold,
            x0=x0,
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
    ) -> CachedThermalModel:
        if not layers:
            raise ValueError("At least one thermal layer is required.")
        if dx_mm <= 0.0 or dy_mm <= 0.0:
            raise ValueError("Grid spacing dx_mm and dy_mm must be positive.")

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
        if a_board is not None and edge_perim is not None and mats.convection_char_length_m is None:
            if mats.convection_orientation != "vertical":
                perim_tot = float(edge_perim.sum())
                area_tot = float(a_board.sum()) * cell_area_m2
                if perim_tot > 1.0e-6 and area_tot > 1.0e-8:
                    char_len_override = max(area_tot / perim_tot, 1.0e-4)

        for src in heat_sources:
            if (
                src.power_w > 0.0
                and src.leadframe_kt_w_per_k > 0.0
                and src.layer in layer_idx
                and isinstance(src.region, tuple)
                and len(src.region) == 4
            ):
                l_s = layer_idx[src.layer]
                cx_s, cy_s, w_s, h_s = (float(v) for v in src.region)
                if w_s > 0.0 and h_s > 0.0:
                    ov_frac = np.clip(
                        _box_overlap_area_mm2(cx_s, cy_s, w_s, h_s, x_arr, y_arr, dx_mm, dy_mm)
                        / (dx_mm * dy_mm),
                        0.0,
                        1.0,
                    )
                    kt_xy[l_s] += float(src.leadframe_kt_w_per_k) * ov_frac

        if a_board is not None:
            a_cond = np.maximum(a_board, 1.0e-3)
            kt_xy *= a_cond[None, :, :]
        else:
            a_cond = None

        node_id = np.arange(n_grid, dtype=np.int64).reshape((n_layers, ny, nx))

        device_power_map_w = np.zeros((n_layers, ny, nx), dtype=np.float64)
        junction_specs: list[_JunctionNodeSpec] = []
        surface_specs: list[_SurfaceDeviceSpec] = []
        for src in heat_sources:
            if src.layer not in layer_idx:
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} references unknown layer {src.layer!r}."
                )
            if src.power_w < 0.0:
                raise ValueError(f"HeatSourceSpec {src.name!r} power_w must be non-negative.")
            if src.tj_max_c is not None and (
                not math.isfinite(float(src.tj_max_c)) or float(src.tj_max_c) <= 0.0
            ):
                raise ValueError(f"HeatSourceSpec {src.name!r} tj_max_c must be positive finite.")
            if src.power_w == 0.0:
                continue
            l_i = layer_idx[src.layer]

            if src.theta_jb_c_per_w is not None:
                theta_jb = float(src.theta_jb_c_per_w)
                if theta_jb <= 0.0 or not math.isfinite(theta_jb):
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} theta_jb_c_per_w must be positive finite."
                    )
                theta_jc = float(src.theta_jc_c_per_w) if src.theta_jc_c_per_w is not None else None
                if theta_jc is not None and (theta_jc < 0.0 or not math.isfinite(theta_jc)):
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} theta_jc_c_per_w must be non-negative finite."
                    )
                hs_rth = (
                    float(src.heatsink_rth_c_per_w)
                    if src.heatsink_rth_c_per_w is not None
                    else None
                )
                if hs_rth is not None and (hs_rth < 0.0 or not math.isfinite(hs_rth)):
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} heatsink_rth_c_per_w must be "
                        "non-negative finite."
                    )
                if theta_jc is not None and hs_rth is not None and (theta_jc + hs_rth) <= 0.0:
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} theta_jc_c_per_w + heatsink_rth_c_per_w "
                        "must be positive."
                    )

                if src.jesd51_footprint_coupling:
                    base_reg = src.region
                    if isinstance(base_reg, tuple) and len(base_reg) == 4:
                        rcx, rcy, rw, rh = (float(v) for v in base_reg)
                        halo_reg: Any = (rcx, rcy, rw + 2.0, rh + 2.0)
                    else:
                        halo_reg = base_reg
                    w_xy = _region_overlap_weights(halo_reg, x_arr, y_arr, dx_mm, dy_mm, a_board)
                    if (
                        src.epad_region is not None
                        and isinstance(src.epad_region, tuple)
                        and len(src.epad_region) == 4
                    ):
                        ecx, ecy, ew, eh = (float(v) for v in src.epad_region)
                        w_ep = _region_overlap_weights(
                            (ecx, ecy, ew + 1.0, eh + 1.0), x_arr, y_arr, dx_mm, dy_mm, a_board
                        )
                        if float(w_ep.sum()) > 0.0 and float(w_xy.sum()) > 0.0:
                            w_xy = 0.55 * w_ep + 0.45 * w_xy
                            w_xy /= float(w_xy.sum())
                    hit_r, hit_c = np.nonzero(w_xy > 0.0)
                    if len(hit_r) == 0:
                        raise ValueError(
                            f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                        )
                    w_vals_xy = w_xy[hit_r, hit_c]
                    l_adj = (
                        1
                        if (n_layers >= 2 and l_i == 0)
                        else (n_layers - 2 if (n_layers >= 2 and l_i == n_layers - 1) else l_i)
                    )
                    if l_adj != l_i:
                        gap_mm = abs(layer_z_mm[l_adj] - layer_z_mm[l_i])
                        plane_factor = np.clip(f_cu[l_adj, hit_r, hit_c] / 0.50, 0.0, 1.0)
                        adj_share = (0.38 * math.exp(-gap_mm / 0.50)) * plane_factor
                        raw_ids = np.concatenate(
                            [node_id[l_i, hit_r, hit_c], node_id[l_adj, hit_r, hit_c]]
                        )
                        raw_weights = np.concatenate(
                            [(1.0 - adj_share) * w_vals_xy, adj_share * w_vals_xy]
                        )
                        nz = raw_weights > 0.0
                        cell_ids = raw_ids[nz]
                        cell_weights = raw_weights[nz]
                    else:
                        cell_ids = node_id[l_i, hit_r, hit_c]
                        cell_weights = w_vals_xy
                else:
                    coupling_region = (
                        src.epad_region if src.epad_region is not None else src.region
                    )
                    w_xy = _region_overlap_weights(
                        coupling_region, x_arr, y_arr, dx_mm, dy_mm, a_board
                    )
                    hit_r, hit_c = np.nonzero(w_xy > 0.0)
                    if len(hit_r) == 0:
                        raise ValueError(
                            f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                        )
                    cell_ids = node_id[l_i, hit_r, hit_c]
                    cell_weights = w_xy[hit_r, hit_c]

                n_cells = len(cell_ids)
                if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0:
                    body_area_m2 = float(src.body_area_mm2) * 1.0e-6
                else:
                    if src.epad_region is not None:
                        body_mask = _terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
                        n_body_cells = int(np.count_nonzero(body_mask)) or n_cells
                    else:
                        n_body_cells = n_cells
                    body_area_m2 = _infer_region_area_m2(src.region, n_body_cells, cell_area_m2)

                g_jb = 1.0 / theta_jb
                g_cells = g_jb * cell_weights
                case_len_m = max(0.5 * math.sqrt(max(body_area_m2, 1.0e-6)), 2.5e-3)
                j_node_idx = n_grid + len(junction_specs)
                junction_specs.append(
                    _JunctionNodeSpec(
                        refdes=src.name,
                        layer=src.layer,
                        layer_idx=l_i,
                        node_idx=j_node_idx,
                        power_w=float(src.power_w),
                        theta_jb_c_per_w=theta_jb,
                        theta_jc_c_per_w=theta_jc,
                        heatsink_rth_c_per_w=hs_rth,
                        tj_max_c=float(src.tj_max_c) if src.tj_max_c is not None else None,
                        body_area_m2=body_area_m2,
                        cell_ids=cell_ids,
                        cell_weights=cell_weights,
                        g_jb=g_jb,
                        g_cells=g_cells,
                        case_char_length_m=case_len_m,
                    )
                )
            else:
                w_surf = _region_overlap_weights(src.region, x_arr, y_arr, dx_mm, dy_mm, a_board)
                hit_r, hit_c = np.nonzero(w_surf > 0.0)
                if len(hit_r) == 0:
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                    )
                w_vals = w_surf[hit_r, hit_c]
                device_power_map_w[l_i, hit_r, hit_c] += float(src.power_w) * w_vals
                surface_specs.append(
                    _SurfaceDeviceSpec(
                        refdes=src.name,
                        layer=src.layer,
                        layer_idx=l_i,
                        power_w=float(src.power_w),
                        theta_ja_c_per_w=(
                            float(src.theta_ja_c_per_w)
                            if src.theta_ja_c_per_w is not None
                            else None
                        ),
                        tj_max_c=float(src.tj_max_c) if src.tj_max_c is not None else None,
                        cell_ids=node_id[l_i, hit_r, hit_c],
                        cell_weights=w_vals,
                    )
                )

        n_total = n_grid + len(junction_specs)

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
            k_z_layer = f_cu * k_cu_arr[:, None, None] + (1.0 - f_cu) * k_diel_z_arr[:, None, None]
            t_diel_gap = np.maximum(dz_m - 0.5 * (t_cu[:-1] + t_cu[1:]), 1.0e-6)
            r_z_cell = (
                (0.5 * t_cu[:-1, None, None]) / (k_z_layer[:-1] * cell_area_m2)
                + (t_diel_gap[:, None, None]) / (k_diel_z_arr[:-1, None, None] * cell_area_m2)
                + (0.5 * t_cu[1:, None, None]) / (k_z_layer[1:] * cell_area_m2)
            )
            g_z_grid = (a_cond[None, :, :] if a_cond is not None else 1.0) / r_z_cell

            inv_dz_m = 1.0 / dz_m

            for raw_via in thermal_vias:
                tvia = _coerce_thermal_via(raw_via)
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
                vw_mm = max(float(tvia.drill_mm), dx_mm)
                vh_mm = max(float(tvia.drill_mm), dy_mm)
                v_area = _box_overlap_area_mm2(
                    tvia.x_mm, tvia.y_mm, vw_mm, vh_mm, x_arr, y_arr, dx_mm, dy_mm
                )
                if a_board is not None:
                    v_masked = v_area * a_board
                    if float(v_masked.sum()) > 0.0:
                        v_area = v_masked
                v_tot = float(v_area.sum())
                if v_tot > 0.0:
                    vr, vc = np.nonzero(v_area > 0.0)
                    vw_norm = v_area[vr, vc] / v_tot
                    g_z_grid[i_lo:i_hi, vr, vc] += (
                        inv_dz_m[i_lo:i_hi, None] * (ka_via * vw_norm[None, :])
                    )
                else:
                    c_idx = int(np.clip(np.argmin(np.abs(x_arr - tvia.x_mm)), 0, nx - 1))
                    r_idx = int(np.clip(np.argmin(np.abs(y_arr - tvia.y_mm)), 0, ny - 1))
                    g_z_grid[i_lo:i_hi, r_idx, c_idx] += ka_via * inv_dz_m[i_lo:i_hi]

            u_z = node_id[:-1, :, :].ravel()
            v_z = node_id[1:, :, :].ravel()
            g_z = g_z_grid.ravel()
        else:
            u_z = np.zeros(0, dtype=np.int64)
            v_z = np.zeros(0, dtype=np.int64)
            g_z = np.zeros(0, dtype=np.float64)

        edge_u_parts = [u_x, u_y, u_z]
        edge_v_parts = [v_x, v_y, v_z]
        edge_g_parts = [g_x, g_y, g_z]
        for junc in junction_specs:
            n_c = len(junc.cell_ids)
            edge_u_parts.append(np.full(n_c, junc.node_idx, dtype=np.int64))
            edge_v_parts.append(junc.cell_ids)
            edge_g_parts.append(junc.g_cells)

        board_sink_diag: np.ndarray | None = None
        if board_sinks:
            board_sink_diag = np.zeros(n_total, dtype=np.float64)
            for sink in board_sinks:
                g_sink = float(sink.conductance_w_per_k)
                if g_sink <= 0.0 or not math.isfinite(g_sink):
                    continue
                if sink.layer is not None and sink.layer not in layer_idx:
                    continue
                w_sink = _region_overlap_weights(sink.region, x_arr, y_arr, dx_mm, dy_mm, a_board)
                sr, sc = np.nonzero(w_sink > 0.0)
                if len(sr) == 0:
                    continue
                sw = w_sink[sr, sc]
                if sink.layer is None:
                    share = g_sink / float(n_layers)
                    for l_s in range(n_layers):
                        np.add.at(board_sink_diag, node_id[l_s, sr, sc], share * sw)
                else:
                    np.add.at(board_sink_diag, node_id[layer_idx[sink.layer], sr, sc], g_sink * sw)

        all_u = np.concatenate(edge_u_parts)
        all_v = np.concatenate(edge_v_parts)
        all_g = np.concatenate(edge_g_parts)

        base_diag, off_rows, off_cols, off_vals = branch_terms(n_total, all_u, all_v, all_g)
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
            k_diel_z_bot=float(k_diel_z_arr[0]),
            junction_specs=tuple(junction_specs),
            surface_specs=tuple(surface_specs),
            board_area_fraction=a_board,
            edge_perimeter_m=edge_perim,
            board_sink_diag=board_sink_diag,
            char_length_override_m=char_len_override,
        )

    def solve_with_joule(
        self,
        joule_power_map_w: np.ndarray | None = None,
        *,
        initial_temp_c: np.ndarray | None = None,
        rad_tol_c: float = 1.0e-3,
        rad_max_iter: int = 8,
        top_n_hotspots: int | None = None,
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

        n_junc = len(self.junction_specs)
        rhs_grid = power_map_w.ravel()
        if n_junc > 0:
            rhs_junc = np.array([j.power_w for j in self.junction_specs], dtype=np.float64)
            rhs = np.concatenate([rhs_grid, rhs_junc])
            total_power_w = float(np.sum(power_map_w)) + float(np.sum(rhs_junc))
        else:
            rhs = rhs_grid
            total_power_w = float(np.sum(power_map_w))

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

        junc_temp_c = np.full(n_junc, self.ambient_temp_c, dtype=np.float64)
        case_temp_c = np.full(n_junc, self.ambient_temp_c, dtype=np.float64)
        g_top_arr = np.zeros(n_junc, dtype=np.float64)
        r_top_amb_arr = np.full(n_junc, math.inf, dtype=np.float64)

        mats = self.materials
        if rad_max_iter < 1:
            raise ValueError("rad_max_iter must be positive.")
        n_rad_loops = rad_max_iter if mats.include_radiation else 1
        clamp_ids = []
        fixed = np.zeros(self.n_total, bool)
        target = np.zeros(self.n_total)
        if mats.edge_clamps:
            xx, yy = np.meshgrid(self.x_coords_mm, self.y_coords_mm)
            for clamp in mats.edge_clamps:
                x, y = clamp.start_mm
                u, v = np.subtract(clamp.end_mm, clamp.start_mm)
                if not (u or v) or clamp.strip_width_mm <= 0:
                    raise ValueError("Invalid clamp dimensions")
                t = np.clip(((xx - x) * u + (yy - y) * v) / (u * u + v * v), 0, 1)
                mask = np.hypot(xx - x - t * u, yy - y - t * v) <= clamp.strip_width_mm + 1e-10
                ids = np.flatnonzero(np.tile(mask.ravel(), self.n_layers))
                if not len(ids) or fixed[ids].any():
                    raise ValueError("Empty or overlapping clamp strips")
                fixed[ids] = True
                target[ids] = clamp.temperature_c - self.ambient_temp_c
                clamp_ids.append(ids)
        temp_dep_conv = bool(mats.use_temp_dependent_convection)
        small_pcb_conv = bool(mats.small_board_convection)
        conv_fn = pcb_natural_convection_h if small_pcb_conv else ipc2152_natural_convection_h
        top_orient, bot_orient = "horizontal_up", "horizontal_down"
        if mats.convection_orientation == "vertical":
            top_orient, bot_orient = "vertical", "vertical"
        elif temp_dep_conv and mats.convection_orientation != "horizontal":
            raise ValueError(
                f"Unsupported convection_orientation {mats.convection_orientation!r}; "
                "expected 'horizontal' or 'vertical'."
            )
        conv_len_m = (
            float(mats.convection_char_length_m)
            if mats.convection_char_length_m is not None
            else (
                self.char_length_override_m
                if self.char_length_override_m is not None
                else _default_convection_char_length_m(
                    self.x_coords_mm,
                    self.y_coords_mm,
                    self.dx_mm,
                    self.dy_mm,
                    mats.convection_orientation
                    if mats.convection_orientation in {"horizontal", "vertical"}
                    else "horizontal",
                )
            )
        )
        forced_pcb_h: float | None = None
        if not temp_dep_conv and small_pcb_conv and mats.airflow_m_per_s is not None:
            forced_pcb_h = pcb_forced_convection_h(
                mats.airflow_m_per_s, conv_len_m, ambient_temp_c=self.ambient_temp_c
            )
        has_forced_mode = (not temp_dep_conv) and (
            mats.airflow_m_per_s is not None
            or mats.forced_h_conv_top_override_w_per_m2k is not None
            or mats.forced_h_conv_bottom_override_w_per_m2k is not None
        )
        top_is_forced = has_forced_mode and (
            mats.forced_h_conv_top_override_w_per_m2k is not None
            or mats.airflow_side in {"both", "top"}
        )
        bot_is_forced = has_forced_mode and (
            mats.forced_h_conv_bottom_override_w_per_m2k is not None
            or mats.airflow_side in {"both", "bottom"}
        )
        single_sided_forced = has_forced_mode and (not top_is_forced or not bot_is_forced)
        if temp_dep_conv or single_sided_forced:
            n_rad_loops = max(rad_max_iter, 30)
        elif n_junc > 0:
            n_rad_loops = max(n_rad_loops, 3)

        surf_area_m2: np.ndarray | float = (
            self.board_area_fraction * self.cell_area_m2
            if self.board_area_fraction is not None
            else self.cell_area_m2
        )
        t_board_m = mm_to_m(max(self.default_board_thickness_mm, 0.2))
        edge_area_m2: np.ndarray | None = (
            self.edge_perimeter_m * t_board_m if self.edge_perimeter_m is not None else None
        )

        solver_used = "spsolve"
        residual_norm = 0.0
        rad_iters = 0
        nonlinear_bc = mats.include_radiation or temp_dep_conv or single_sided_forced
        g_edge_top_last = np.zeros((self.ny, self.nx), dtype=np.float64)
        g_edge_bot_last = np.zeros((self.ny, self.nx), dtype=np.float64)
        h_conv_top_last: np.ndarray | float = mats.h_conv_top_w_per_m2k
        h_conv_bot_last: np.ndarray | float = mats.h_conv_bottom_w_per_m2k

        prev_diag: np.ndarray | None = None
        for rad_step in range(1, n_rad_loops + 1):
            rad_iters = rad_step
            diag = (
                self.base_diag + self.board_sink_diag
                if self.board_sink_diag is not None
                else self.base_diag.copy()
            )

            if mats.include_radiation:
                h_rad_top = linearized_radiation_h(temp_c[0], self.ambient_temp_c, mats.emissivity)
                h_rad_bot = linearized_radiation_h(temp_c[-1], self.ambient_temp_c, mats.emissivity)
            else:
                h_rad_top = np.zeros((self.ny, self.nx), dtype=np.float64)
                h_rad_bot = np.zeros((self.ny, self.nx), dtype=np.float64)

            if temp_dep_conv:
                h_conv_top: np.ndarray | float = conv_fn(
                    temp_c[0] - self.ambient_temp_c,
                    conv_len_m,
                    top_orient,
                    ambient_temp_c=self.ambient_temp_c,
                )
                h_conv_bot: np.ndarray | float = conv_fn(
                    temp_c[-1] - self.ambient_temp_c,
                    conv_len_m,
                    bot_orient,
                    ambient_temp_c=self.ambient_temp_c,
                )
            elif has_forced_mode:
                if mats.forced_h_conv_top_override_w_per_m2k is not None:
                    h_conv_top = float(mats.forced_h_conv_top_override_w_per_m2k)
                elif top_is_forced:
                    h_conv_top = forced_pcb_h if forced_pcb_h is not None else mats.h_conv_top_w_per_m2k
                else:
                    h_conv_top = conv_fn(
                        temp_c[0] - self.ambient_temp_c,
                        conv_len_m,
                        top_orient,
                        ambient_temp_c=self.ambient_temp_c,
                    )
                if mats.forced_h_conv_bottom_override_w_per_m2k is not None:
                    h_conv_bot = float(mats.forced_h_conv_bottom_override_w_per_m2k)
                elif bot_is_forced:
                    h_conv_bot = forced_pcb_h if forced_pcb_h is not None else mats.h_conv_bottom_w_per_m2k
                else:
                    h_conv_bot = conv_fn(
                        temp_c[-1] - self.ambient_temp_c,
                        conv_len_m,
                        bot_orient,
                        ambient_temp_c=self.ambient_temp_c,
                    )
            else:
                h_conv_top = mats.h_conv_top_w_per_m2k
                h_conv_bot = mats.h_conv_bottom_w_per_m2k
            h_conv_top_last = h_conv_top
            h_conv_bot_last = h_conv_bot

            h_eff_top = (h_conv_top + h_rad_top) / (
                1.0 + (h_conv_top + h_rad_top) * mats.coating_top_m2k_per_w
            )
            h_eff_bot = (h_conv_bot + h_rad_bot) / (
                1.0 + (h_conv_bot + h_rad_bot) * mats.coating_bottom_m2k_per_w
            )
            h_top = np.broadcast_to(h_eff_top * surf_area_m2, (self.ny, self.nx))
            if self.n_layers == 1:
                t_sub = mm_to_m(self.default_board_thickness_mm)
                h_tot_bot = h_eff_bot / (1.0 + h_eff_bot * (t_sub / self.k_diel_z_bot))
                g_bot = np.broadcast_to(h_tot_bot * surf_area_m2, (self.ny, self.nx))
            else:
                g_bot = np.broadcast_to(h_eff_bot * surf_area_m2, (self.ny, self.nx))

            np.add.at(diag, self.top_ids, h_top.ravel())
            np.add.at(diag, self.bot_ids, g_bot.ravel())

            if edge_area_m2 is not None:
                t_edge = 0.5 * (temp_c[0] + temp_c[-1])
                h_rad_edge = (
                    linearized_radiation_h(t_edge, self.ambient_temp_c, mats.emissivity)
                    if mats.include_radiation
                    else 0.0
                )
                if temp_dep_conv:
                    h_conv_edge: np.ndarray | float = conv_fn(
                        t_edge - self.ambient_temp_c,
                        max(t_board_m, 1.5e-3),
                        "vertical",
                        ambient_temp_c=self.ambient_temp_c,
                    )
                elif forced_pcb_h is not None:
                    h_conv_edge = pcb_forced_convection_h(
                        mats.airflow_m_per_s or 0.0,
                        max(t_board_m, 1.5e-3),
                        ambient_temp_c=self.ambient_temp_c,
                    )
                else:
                    h_conv_edge = 0.5 * (mats.h_conv_top_w_per_m2k + mats.h_conv_bottom_w_per_m2k)
                g_edge_tot = (h_conv_edge + h_rad_edge) * edge_area_m2
                if self.n_layers == 1:
                    g_edge_top_last = g_edge_tot
                    g_edge_bot_last = np.zeros_like(g_edge_tot)
                    np.add.at(diag, self.top_ids, g_edge_top_last.ravel())
                else:
                    g_edge_top_last = 0.5 * g_edge_tot
                    g_edge_bot_last = 0.5 * g_edge_tot
                    np.add.at(diag, self.top_ids, g_edge_top_last.ravel())
                    np.add.at(diag, self.bot_ids, g_edge_bot_last.ravel())

            # Couple 2R junction nodes to ambient via top-side conductance G_top.
            for k, junc in enumerate(self.junction_specs):
                if junc.theta_jc_c_per_w is not None:
                    if junc.heatsink_rth_c_per_w is not None:
                        r_top_amb = junc.heatsink_rth_c_per_w
                        g_top = 1.0 / (junc.theta_jc_c_per_w + r_top_amb)
                    else:
                        h_rad_case = (
                            float(
                                linearized_radiation_h(
                                    case_temp_c[k], self.ambient_temp_c, mats.emissivity
                                )
                            )
                            if mats.include_radiation
                            else 0.0
                        )
                        is_bot = self.n_layers > 1 and junc.layer_idx == self.n_layers - 1
                        case_len = junc.case_char_length_m if small_pcb_conv else conv_len_m
                        case_override = (
                            mats.forced_h_conv_bottom_override_w_per_m2k
                            if is_bot
                            else mats.forced_h_conv_top_override_w_per_m2k
                        )
                        side_forced = bot_is_forced if is_bot else top_is_forced
                        if case_override is not None:
                            h_conv_case = float(case_override)
                        elif temp_dep_conv or (has_forced_mode and not side_forced):
                            case_orient = bot_orient if is_bot else top_orient
                            h_conv_case = float(
                                conv_fn(
                                    case_temp_c[k] - self.ambient_temp_c,
                                    case_len,
                                    case_orient,
                                    ambient_temp_c=self.ambient_temp_c,
                                )
                            )
                        elif forced_pcb_h is not None:
                            h_conv_case = pcb_forced_convection_h(
                                mats.airflow_m_per_s or 0.0,
                                case_len,
                                ambient_temp_c=self.ambient_temp_c,
                            )
                        else:
                            h_conv_case = (
                                mats.h_conv_bottom_w_per_m2k
                                if is_bot
                                else mats.h_conv_top_w_per_m2k
                            )
                        h_eff_case = h_conv_case + h_rad_case
                        if junc.body_area_m2 > 0.0 and h_eff_case > 0.0:
                            r_top_amb = 1.0 / (junc.body_area_m2 * h_eff_case)
                            g_top = 1.0 / (junc.theta_jc_c_per_w + r_top_amb)
                            if rad_step >= 2 or initial_temp_c is not None:
                                dt_b = max(
                                    0.0,
                                    float(np.sum(junc.cell_weights * temp_c.ravel()[junc.cell_ids]))
                                    - self.ambient_temp_c,
                                )
                                if dt_b > 0.0 and g_top * dt_b > 0.95 * junc.power_w:
                                    g_top = 0.95 * junc.power_w / max(dt_b, 1.0e-9)
                                    r_top_amb = (
                                        max(0.0, (1.0 / g_top) - junc.theta_jc_c_per_w)
                                        if g_top > 0.0
                                        else math.inf
                                    )
                        else:
                            r_top_amb = math.inf
                            g_top = 0.0
                elif junc.heatsink_rth_c_per_w is not None and junc.heatsink_rth_c_per_w > 0.0:
                    r_top_amb = junc.heatsink_rth_c_per_w
                    g_top = 1.0 / r_top_amb
                else:
                    r_top_amb = math.inf
                    g_top = 0.0

                r_top_amb_arr[k] = r_top_amb
                g_top_arr[k] = g_top
                diag[junc.node_idx] += g_top

            # Exact M-matrix maximum principle certificate on large grids: when boundary
            # conductance change |d_diag_i * dT_i| <= gamma * g_amb_i everywhere on boundary nodes,
            # ||T_next - T_cur||_inf <= gamma is guaranteed without another 3D linear solve.
            if (
                rad_step >= 2
                and prev_diag is not None
                and self.n_grid >= 50_000
                and not clamp_ids
            ):
                d_diff = np.abs(diag - prev_diag)
                # Excess to ambient at every boundary/junction node is (diag - base_diag).
                g_amb = diag - self.base_diag
                chg = d_diff > 0.0
                if not np.any(chg):
                    max_diff = 0.0
                    rad_iters = rad_step - 1
                    break
                cur_dt = (
                    np.concatenate(
                        [
                            (temp_c - self.ambient_temp_c).ravel(),
                            junc_temp_c - self.ambient_temp_c,
                        ]
                    )
                    if n_junc > 0
                    else (temp_c - self.ambient_temp_c).ravel()
                )
                if np.all(g_amb[chg] > 1e-30):
                    gamma = float(np.max((d_diff[chg] * np.abs(cur_dt[chg])) / g_amb[chg]))
                    if gamma <= 0.5 * rad_tol_c:
                        max_diff = gamma
                        rad_iters = rad_step - 1
                        break
            prev_diag = diag.copy()

            if len(self._csr_diag_slots) == self.n_total:
                csr_data = self._base_csr_data.copy()
                csr_data[self._csr_diag_slots] = diag + self._off_diag_contrib
                mat_csr = csr_matrix(
                    (csr_data, self._csr_indices, self._csr_indptr),
                    shape=(self.n_total, self.n_total),
                    copy=False,
                )
            else:
                mat_csr = coo_matrix(
                    (np.concatenate([diag, self.off_vals]), (self.mat_rows, self.mat_cols)),
                    shape=(self.n_total, self.n_total),
                ).tocsr()

            x0_vec = (
                np.concatenate(
                    [(temp_c - self.ambient_temp_c).ravel(), junc_temp_c - self.ambient_temp_c]
                )
                if n_junc > 0
                else (temp_c - self.ambient_temp_c).ravel()
            )
            free = ~fixed if clamp_ids else slice(None)
            matrix = mat_csr[free][:, free] if clamp_ids else mat_csr
            reduced_rhs = (rhs - mat_csr @ target)[free] if clamp_ids else rhs
            x0_arg = (
                None
                if (
                    rad_step == 1
                    and not clamp_ids
                    and self._has_board_device_heat
                    and not np.any(x0_vec)
                )
                else x0_vec[free]
            )
            delta_t_flat, solver_used, residual_norm = self._solve_spd(
                matrix,
                reduced_rhs,
                x0=x0_arg,
            )
            if clamp_ids:
                full = target.copy()
                full[free] = delta_t_flat
                delta_t_flat = full
            next_temp_c = self.ambient_temp_c + delta_t_flat[: self.n_grid].reshape(
                (self.n_layers, self.ny, self.nx)
            )
            max_diff = float(np.max(np.abs(next_temp_c - temp_c)))
            temp_c = next_temp_c
            h_top_solved = h_top
            g_bot_solved = g_bot
            g_edge_top_solved = g_edge_top_last
            g_edge_bot_solved = g_edge_bot_last
            g_top_solved = g_top_arr.copy()
            mat_csr_solved = mat_csr
            matrix_solved = matrix

            bare_reverse_heat = False
            if n_junc > 0:
                next_junc_temp_c = self.ambient_temp_c + delta_t_flat[self.n_grid :]
                junc_diff = float(np.max(np.abs(next_junc_temp_c - junc_temp_c)))
                max_diff = max(max_diff, junc_diff)
                junc_temp_c = next_junc_temp_c
                t_flat_cur = temp_c.ravel()
                for k, junc in enumerate(self.junction_specs):
                    if junc.theta_jc_c_per_w is not None and math.isfinite(r_top_amb_arr[k]):
                        denom = junc.theta_jc_c_per_w + r_top_amb_arr[k]
                        frac = r_top_amb_arr[k] / denom if denom > 0.0 else 1.0
                        case_temp_c[k] = (
                            self.ambient_temp_c + (junc_temp_c[k] - self.ambient_temp_c) * frac
                        )
                    else:
                        case_temp_c[k] = junc_temp_c[k]
                    if junc.heatsink_rth_c_per_w is None and junc.power_w > 0.0:
                        tb_k = float(np.sum(junc.cell_weights * t_flat_cur[junc.cell_ids]))
                        if junc_temp_c[k] + 1.0e-7 < tb_k:
                            bare_reverse_heat = True

            if not bare_reverse_heat and (not nonlinear_bc or max_diff <= rad_tol_c):
                break

        temp_flat = temp_c.ravel()
        out_power_map_w = power_map_w.copy()
        out_power_flat = out_power_map_w.ravel()
        device_results: list[DeviceThermalResult] = []

        for k, junc in enumerate(self.junction_specs):
            t_j = float(junc_temp_c[k])
            t_b_cells = temp_flat[junc.cell_ids]
            t_board_eff = float(np.sum(junc.cell_weights * t_b_cells))
            q_cells = junc.g_cells * (t_j - t_b_cells)
            np.add.at(out_power_flat, junc.cell_ids, q_cells)
            heat_to_board_w = float(np.sum(q_cells))
            heat_to_top_w = float(g_top_solved[k] * (t_j - self.ambient_temp_c))
            ratio = heat_to_board_w / junc.power_w if junc.power_w > 0.0 else 1.0
            margin_c = (junc.tj_max_c - t_j) if junc.tj_max_c is not None else None
            over_temp = bool(junc.tj_max_c is not None and t_j > junc.tj_max_c)
            device_results.append(
                DeviceThermalResult(
                    refdes=junc.refdes,
                    layer=junc.layer,
                    power_w=junc.power_w,
                    board_temp_c=t_board_eff,
                    junction_temp_c=t_j,
                    tj_max_c=junc.tj_max_c,
                    margin_c=margin_c,
                    over_temp=over_temp,
                    heat_to_board_w=heat_to_board_w,
                    heat_to_top_w=heat_to_top_w,
                    heat_to_board_ratio=ratio,
                    model_kind="2r",
                )
            )

        for surf in self.surface_specs:
            t_board_eff = float(np.sum(surf.cell_weights * temp_flat[surf.cell_ids]))
            if surf.theta_ja_c_per_w is not None and surf.theta_ja_c_per_w > 0.0:
                # Add only internal junction-to-board characterization drop (Psi_JB ~= 0.35 * theta_JA)
                # onto the already-solved local PCB temperature: avoids double-counting board spreading
                # + ambient convection while guaranteeing Tj > T_board (2nd law) under neighbor heating.
                t_j = float(
                    t_board_eff + surf.power_w * (_PSI_JB_FROM_THETA_JA_RATIO * surf.theta_ja_c_per_w)
                )
            else:
                t_j = t_board_eff
            margin_c = (surf.tj_max_c - t_j) if surf.tj_max_c is not None else None
            over_temp = bool(surf.tj_max_c is not None and t_j > surf.tj_max_c)
            device_results.append(
                DeviceThermalResult(
                    refdes=surf.refdes,
                    layer=surf.layer,
                    power_w=surf.power_w,
                    board_temp_c=t_board_eff,
                    junction_temp_c=t_j,
                    tj_max_c=surf.tj_max_c,
                    margin_c=margin_c,
                    over_temp=over_temp,
                    heat_to_board_w=surf.power_w,
                    heat_to_top_w=0.0,
                    heat_to_board_ratio=1.0,
                    model_kind="surface",
                )
            )

        device_results.sort(key=lambda d: d.refdes)

        self._last_converged_matrix = matrix_solved
        self._last_converged_free = free
        self._last_converged_clamped = bool(clamp_ids)

        temp_rise_c = temp_c - self.ambient_temp_c
        if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
            on_board = self.board_area_fraction > 0.0
            peak_temp_c = float(np.max(temp_c[:, on_board]))
            peak_temp_rise_c = float(np.max(temp_rise_c[:, on_board]))
        else:
            peak_temp_c = float(np.max(temp_c))
            peak_temp_rise_c = float(np.max(temp_rise_c))
        if self.board_area_fraction is not None and float(self.board_area_fraction.sum()) > 0.0:
            w_mean = self.board_area_fraction[None, :, :]
            mean_temp_c = float(np.sum(temp_c * w_mean) / (self.n_layers * float(w_mean.sum())))
        else:
            mean_temp_c = float(np.mean(temp_c))

        eff_top_n = self.top_n_hotspots if top_n_hotspots is None else int(top_n_hotspots)
        hotspots = _extract_thermal_hotspots(
            layer_names=self.layer_names,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            temperature_c=temp_c,
            ambient_temp_c=self.ambient_temp_c,
            power_map_w=out_power_map_w,
            top_n=eff_top_n,
            min_separation_mm=self.min_hotspot_separation_mm,
            board_area_fraction=self.board_area_fraction,
        )

        rise = temp_c - self.ambient_temp_c
        edge_heat_w = (
            float(np.sum(g_edge_top_solved * rise[0]) + np.sum(g_edge_bot_solved * rise[-1]))
            if edge_area_m2 is not None
            else 0.0
        )
        board_sink_heat_w = (
            float(np.sum(self.board_sink_diag[: self.n_grid] * rise.ravel()))
            if self.board_sink_diag is not None
            else 0.0
        )
        top_package_heat_w = float(np.sum(g_top_solved * (junc_temp_c - self.ambient_temp_c)))
        ambient_heat_w = (
            float(np.sum(h_top_solved * rise[0]) + np.sum(g_bot_solved * rise[-1]))
            + edge_heat_w
            + board_sink_heat_w
            + top_package_heat_w
        )
        return Thermal25DResult(
            ambient_heat_w=ambient_heat_w,
            edge_heat_w=edge_heat_w,
            board_sink_heat_w=board_sink_heat_w,
            top_package_heat_w=top_package_heat_w,
            mean_h_conv_top_w_per_m2k=float(np.mean(h_conv_top_last)),
            mean_h_conv_bottom_w_per_m2k=float(np.mean(h_conv_bot_last)),
            clamp_heat_w=(
                removed := [
                    float((rhs - mat_csr_solved @ delta_t_flat)[ids].sum()) for ids in clamp_ids
                ]
            ),
            heat_balance_error_w=abs(ambient_heat_w + sum(removed) - total_power_w),
            boundary_converged=bool(not nonlinear_bc or max_diff <= rad_tol_c),
            layer_names=self.layer_names,
            layer_z_mm=self.layer_z_mm,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            ambient_temp_c=self.ambient_temp_c,
            temperature_c=temp_c,
            temp_rise_c=temp_rise_c,
            power_map_w=out_power_map_w,
            total_power_w=total_power_w,
            peak_temp_c=peak_temp_c,
            peak_temp_rise_c=peak_temp_rise_c,
            mean_temp_c=mean_temp_c,
            hotspots=hotspots,
            solver_used=solver_used,
            residual_norm=residual_norm,
            radiation_iterations=rad_iters,
            device_results=device_results,
        )

    def compute_device_self_rth_c_per_w(self) -> dict[str, float]:
        """Compute exact linearized in-situ self thermal resistance Theta_JA,self (K/W) per device.

        Reuses the cached SPD factorization of the last converged boundary matrix so each device
        requires only one back-solve with unit 1 W injection.
        """
        matrix = getattr(self, "_last_converged_matrix", None)
        if matrix is None:
            return {}
        free = getattr(self, "_last_converged_free", slice(None))
        clamped = bool(getattr(self, "_last_converged_clamped", False))
        self_rth: dict[str, float] = {}

        for junc in self.junction_specs:
            rhs_u = np.zeros(self.n_total, dtype=np.float64)
            rhs_u[junc.node_idx] = 1.0
            u_free, _, _ = self._solve_spd(
                matrix,
                rhs_u[free] if clamped else rhs_u,
            )
            if clamped:
                u = np.zeros(self.n_total, dtype=np.float64)
                u[free] = u_free
            else:
                u = u_free
            self_rth[junc.refdes] = max(float(u[junc.node_idx]), 1.0e-6)

        for surf in self.surface_specs:
            rhs_u = np.zeros(self.n_total, dtype=np.float64)
            rhs_u[surf.cell_ids] = surf.cell_weights
            u_free, _, _ = self._solve_spd(
                matrix,
                rhs_u[free] if clamped else rhs_u,
            )
            if clamped:
                u = np.zeros(self.n_total, dtype=np.float64)
                u[free] = u_free
            else:
                u = u_free
            r_ba = float(np.sum(surf.cell_weights * u[surf.cell_ids]))
            psi_jb = (
                _PSI_JB_FROM_THETA_JA_RATIO * surf.theta_ja_c_per_w
                if (surf.theta_ja_c_per_w is not None and surf.theta_ja_c_per_w > 0.0)
                else 0.0
            )
            self_rth[surf.refdes] = max(r_ba + psi_jb, 1.0e-6)

        return self_rth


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
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
) -> Thermal25DResult:
    """Solve steady-state 2.5D anisotropic PCB thermal conduction + convection/radiation."""
    if edge_clamps:
        materials = replace(materials or default_thermal_material_props(), edge_clamps=edge_clamps)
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
        board_area_fraction=board_area_fraction,
        edge_perimeter_m=edge_perimeter_m,
        board_sinks=board_sinks,
    )
    return model.solve_with_joule(
        joule_power_map_w=joule_power_map_w,
        initial_temp_c=initial_temp_c,
        rad_tol_c=rad_tol_c,
        rad_max_iter=rad_max_iter,
    )


def _report_iteration(step: int, limit: int, delta: float, tol: float) -> None:
    tracker = current_progressive_tracker()
    if tracker is not None:
        detail = f"电热耦合迭代第 {step} 轮（最大温差 {delta:.3g} K）"
        tracker.update_subprogress(
            "thermal_coupled", 1.0 if delta <= tol else step / limit, detail, step, limit
        )
        tracker.emit_solver_event("thermal_iteration", {
            "iteration": step, "max_iter": limit, "max_delta_t_c": delta, "detail_zh": detail,
        })
        if step == 1:
            record_progress_hook("thermal_iteration", limit)
    check_solver_cancelled()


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
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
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
    check_solver_cancelled()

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
        check_solver_cancelled()
        if ir_model is not None and th_model is not None:
            ir_res = ir_model.solve_with_temperature(
                temp_field, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )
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
                coupled_roi=coupled_roi, contact_calibration=contact_calibration,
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
        _report_iteration(step, max_iter, raw_diff, tol_c)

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


def _batch_polygons_from_items(
    items: Sequence[Any], x_coords_mm: np.ndarray, y_coords_mm: np.ndarray
) -> list[Any]:
    """Vectorized Shapely 2 construction for CopperPolygon batches (culls sub-grid pads)."""
    simple_cp: list[Any] = []
    other_geoms: list[Any] = []
    for item in items:
        if isinstance(item, BaseGeometry):
            g = _extract_polygonal(item)
            if not g.is_empty:
                other_geoms.extend(shapely.get_parts(g))
        elif (
            hasattr(item, "exterior_mm")
            and hasattr(item, "holes_mm")
            and not item.holes_mm
            and len(item.exterior_mm) >= 3
        ):
            simple_cp.append(item)
        else:
            g = _to_polygon_geom(item)
            if not g.is_empty:
                other_geoms.extend(shapely.get_parts(g))

    if not simple_cp:
        return other_geoms

    coord_chunks: list[np.ndarray] = []
    idx_chunks: list[np.ndarray] = []
    p_x0: list[float] = []
    p_x1: list[float] = []
    p_y0: list[float] = []
    p_y1: list[float] = []
    cand_arrays: list[np.ndarray] = []
    for cp in simple_cp:
        arr = np.asarray(cp.exterior_mm, dtype=np.float64)
        p_x0.append(float(arr[:, 0].min()))
        p_x1.append(float(arr[:, 0].max()))
        p_y0.append(float(arr[:, 1].min()))
        p_y1.append(float(arr[:, 1].max()))
        cand_arrays.append(arr)

    c_lo = np.searchsorted(x_coords_mm, np.asarray(p_x0) - 1.0e-9, side="left")
    c_hi = np.searchsorted(x_coords_mm, np.asarray(p_x1) + 1.0e-9, side="right")
    r_lo = np.searchsorted(y_coords_mm, np.asarray(p_y0) - 1.0e-9, side="left")
    r_hi = np.searchsorted(y_coords_mm, np.asarray(p_y1) + 1.0e-9, side="right")
    hit_grid = np.flatnonzero((c_lo < c_hi) & (r_lo < r_hi))

    out_idx = 0
    for idx_hit in hit_grid.tolist():
        arr = cand_arrays[idx_hit]
        if arr[0, 0] != arr[-1, 0] or arr[0, 1] != arr[-1, 1]:
            arr = np.vstack((arr, arr[0:1]))
        if len(arr) < 4:
            continue
        coord_chunks.append(arr)
        idx_chunks.append(np.full(len(arr), out_idx, dtype=np.intp))
        out_idx += 1

    if coord_chunks:
        all_coords = np.vstack(coord_chunks)
        all_idx = np.concatenate(idx_chunks)
        rings = shapely.linearrings(all_coords, indices=all_idx)
        polys = shapely.polygons(rings)
        valid = shapely.is_valid(polys)
        if not np.all(valid):
            polys = polys.copy()
            polys[~valid] = shapely.make_valid(polys[~valid])
        non_empty = polys[~shapely.is_empty(polys)]
        if len(non_empty):
            parts, _ = shapely.get_parts(non_empty, return_index=True)
            is_poly = shapely.get_type_id(parts) == 3  # Polygon == 3
            if np.any(is_poly):
                other_geoms.extend(parts[is_poly].tolist())
    return other_geoms


def _rasterize_board_copper_fill(
    board: BoardGeometry,
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    solved_copper: Mapping[str, DcIr25DResult] | None = None,
) -> np.ndarray:
    """Fast rasterization of ALL nets' copper per layer for board-wide thermal fill."""
    n_layers = len(layer_names)
    ny = len(y_coords_mm)
    nx = len(x_coords_mm)
    fill = np.zeros((n_layers, ny, nx), dtype=np.float64)
    layer_idx = {name: i for i, name in enumerate(layer_names)}
    # Already discretized nets take precedence. Do not refill antipads with raw pours
    # or count subcell traces as a whole row of copper a second time.
    solved = solved_copper or {}
    for result in solved.values():
        if (
            result.layer_names != layer_names
            or result.dx_mm != dx_mm
            or result.dy_mm != dy_mm
            or not np.array_equal(result.x_coords_mm, x_coords_mm)
            or not np.array_equal(result.y_coords_mm, y_coords_mm)
        ):
            raise ValueError("Thermal and electrical lattices must coincide.")
        fraction = result.conductance_scale
        np.maximum(
            fill,
            result.copper_mask
            if fraction is None
            else np.where(result.copper_mask, np.minimum(fraction, 1.0), 0.0),
            out=fill,
        )

    raw_polys_by_layer: list[list[Any]] = [[] for _ in range(n_layers)]
    poured_pairs: set[tuple[str, str]] = set()
    for poly in board.polygons:
        poured_pairs.add((poly.net, poly.layer))
        if poly.net in solved:
            continue
        l_i = layer_idx.get(poly.layer)
        if l_i is not None:
            raw_polys_by_layer[l_i].append(poly)

    for pour in getattr(board, "pours", ()) or ():
        if pour.net in solved or (pour.net, pour.layer) in poured_pairs:
            continue
        l_i = layer_idx.get(pour.layer)
        if l_i is not None and len(pour.exterior_mm) >= 3:
            raw_polys_by_layer[l_i].append(pour.exterior_mm)

    multilayer_tokens = frozenset({"multi-layer", "multilayer", "multi", "all", "through", "tht"})
    rect_pads_by_layer: list[list[tuple[int, Any]]] = [[] for _ in range(n_layers)]
    for pad in board.pads:
        if pad.net in solved or not pad.is_conductive:
            continue
        is_ml_pad = pad.layer not in layer_idx and (
            pad.layer.strip().lower() in multilayer_tokens or pad.drill_mm > 0.0
        )
        c_polys = getattr(pad, "copper_polygons", ()) or ()
        if c_polys:
            for cp in c_polys:
                l_i = layer_idx.get(cp.layer)
                if l_i is not None:
                    raw_polys_by_layer[l_i].append(cp)
                elif cp.layer.strip().lower() in multilayer_tokens or is_ml_pad:
                    for ml_i in range(n_layers):
                        raw_polys_by_layer[ml_i].append(cp)
            continue
        l_i = layer_idx.get(pad.layer)
        if l_i is not None:
            rect_pads_by_layer[l_i].append((1, pad))
        elif is_ml_pad:
            for ml_i in range(n_layers):
                rect_pads_by_layer[ml_i].append((1, pad))

    for via in board.vias:
        if via.net in solved or via.pad_mm <= 0.0:
            continue
        if via.start_layer in layer_idx and via.end_layer in layer_idx:
            lo = min(layer_idx[via.start_layer], layer_idx[via.end_layer])
            hi = max(layer_idx[via.start_layer], layer_idx[via.end_layer])
            v_disk = (via.x_mm, via.y_mm, 0.5 * via.pad_mm)
            for l_v in range(lo, hi + 1):
                raw_polys_by_layer[l_v].append(v_disk)

    traces_by_layer: list[list[tuple[int, Any]]] = [[] for _ in range(n_layers)]
    for tr in board.traces:
        if tr.net in solved:
            continue
        l_i = layer_idx.get(tr.layer)
        if l_i is not None:
            traces_by_layer[l_i].append((1, tr))

    def _raster_poly_chunk(job: tuple[int, Any]) -> tuple[int, np.ndarray]:
        l_i, chunk = job
        pm = np.zeros((ny, nx), dtype=bool)
        if isinstance(chunk, np.ndarray):
            buf = shapely.buffer(chunk, 1.0e-9, quad_segs=2)
            shapely.prepare(buf)
            for p_ids, r_c, c_c in window_cells(
                *grid_windows(chunk, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
            ):
                hit = shapely.contains_xy(buf[p_ids], x_coords_mm[c_c], y_coords_mm[r_c])
                pm[r_c[hit], c_c[hit]] = True
            return l_i, pm

        # Single perforated plane polygon (>= 16 holes)
        part = chunk
        n_holes = shapely.get_num_interior_rings(part)
        ext_poly = shapely.polygons(shapely.get_exterior_ring(part))
        ext_buf = shapely.buffer(ext_poly, 1.0e-9, quad_segs=16)
        shapely.prepare(ext_buf)
        for _, r_e, c_e in window_cells(
            *grid_windows([ext_poly], x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        ):
            hit_e = shapely.contains_xy(ext_buf, x_coords_mm[c_e], y_coords_mm[r_e])
            pm[r_e[hit_e], c_e[hit_e]] = True
        hole_rings = [shapely.get_interior_ring(part, h_i) for h_i in range(n_holes)]
        hole_polys = shapely.polygons(hole_rings)
        hole_buf = shapely.buffer(hole_polys, -1.0e-9, quad_segs=4)
        shapely.prepare(hole_buf)
        for h_ids, r_h, c_h in window_cells(
            *grid_windows(hole_polys, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        ):
            in_h = shapely.contains_xy(hole_buf[h_ids], x_coords_mm[c_h], y_coords_mm[r_h])
            pm[r_h[in_h], c_h[in_h]] = False
        return l_i, pm

    def _raster_trace_chunk(job: tuple[int, list[tuple[int, Any]]]) -> tuple[int, np.ndarray]:
        l_i, chunk_tr = job
        owned = rasterize_ownership(
            (),
            chunk_tr,
            (),
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
        )
        return l_i, owned.primary != 0

    def _raster_pads_layer(l_i: int) -> np.ndarray | None:
        if not rect_pads_by_layer[l_i]:
            return None
        owned = rasterize_ownership(
            (),
            (),
            rect_pads_by_layer[l_i],
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
        )
        return owned.primary != 0

    parallel = (
        len(board.traces) + len(board.pads) >= 128
        or n_layers * ny * nx >= 65536
    )

    # Convert CopperPolygons per layer in vectorized Shapely 2 batches, then shard >=512-item
    # outer pad layers and >=4096-trace layers across workers so no single layer bottlenecks.
    layer_parts = geometry_map(
        lambda l_i: _batch_polygons_from_items(raw_polys_by_layer[l_i], x_coords_mm, y_coords_mm)
        if raw_polys_by_layer[l_i]
        else [],
        range(n_layers),
        parallel=parallel,
    )
    poly_jobs: list[tuple[int, Any]] = []
    for l_i, parts_l in enumerate(layer_parts):
        if not parts_l:
            continue
        simple_l: list[Any] = []
        for part in parts_l:
            if shapely.get_num_interior_rings(part) >= 16:
                poly_jobs.append((l_i, part))
            else:
                simple_l.append(part)
        if simple_l:
            for st in range(0, len(simple_l), 512):
                poly_jobs.append((l_i, np.asarray(simple_l[st : st + 512], dtype=object)))

    trace_jobs: list[tuple[int, list[tuple[int, Any]]]] = []
    for l_i, tr_l in enumerate(traces_by_layer):
        if tr_l:
            for st in range(0, len(tr_l), 4096):
                trace_jobs.append((l_i, tr_l[st : st + 4096]))

    masks = np.zeros((n_layers, ny, nx), dtype=bool)
    if poly_jobs:
        for l_i, pm in geometry_map(_raster_poly_chunk, poly_jobs, parallel=parallel):
            masks[l_i] |= pm
    if trace_jobs:
        for l_i, tm in geometry_map(_raster_trace_chunk, trace_jobs, parallel=parallel):
            masks[l_i] |= tm
    pad_masks = geometry_map(_raster_pads_layer, range(n_layers), parallel=parallel)
    for l_i, pdm in enumerate(pad_masks):
        if pdm is not None:
            masks[l_i] |= pdm
    fill[masks] = 1.0
    return fill


_USB_REF_RE = re.compile(r"^USB\d*$", re.I)
_USB_FP_RE = re.compile(r"USB|TYPE[-_]?C|AM180", re.I)
_CONN_REF_RE = re.compile(r"^(?:J|CN|CON|P|H|JP|SWD|XT|DC|PWR|TB)\d+$", re.I)
_CONN_FP_RE = re.compile(
    r"IDC|HEADER|PINHEADER|CONN|JST|MOLEX|TERMINAL|BARREL|JACK|RJ45|HDMI|SMA|XT30|XT60",
    re.I,
)
_MTG_REF_RE = re.compile(r"^(?:MH|MTG|M)\d+$", re.I)
_MTG_FP_RE = re.compile(r"MOUNTINGHOLE|STANDOFF|MTG", re.I)
_NON_SINK_REF_RE = re.compile(
    r"^(?:U|IC|VR|REG|LDO|Q|MOS|D|LED|R|C|L|FB|F|TP|FID|X|Y|SW|KEY)\d*", re.I
)


def compute_board_thermal_copper_fill(
    board: BoardGeometry,
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    solved_copper: Mapping[str, DcIr25DResult] | None = None,
) -> np.ndarray:
    """2x2 sub-cell supersampled thermal copper fill resolving clearance moats, pours, and THT pads."""
    nx = len(x_coords_mm)
    ny = len(y_coords_mm)
    uniform = (
        nx > 0
        and ny > 0
        and (nx <= 1 or bool(np.allclose(np.diff(x_coords_mm), dx_mm, rtol=1.0e-5, atol=1.0e-7)))
        and (ny <= 1 or bool(np.allclose(np.diff(y_coords_mm), dy_mm, rtol=1.0e-5, atol=1.0e-7)))
    )
    if uniform:
        xs_2x = np.empty(2 * nx, dtype=np.float64)
        xs_2x[0::2] = x_coords_mm - 0.25 * dx_mm
        xs_2x[1::2] = x_coords_mm + 0.25 * dx_mm
        ys_2x = np.empty(2 * ny, dtype=np.float64)
        ys_2x[0::2] = y_coords_mm - 0.25 * dy_mm
        ys_2x[1::2] = y_coords_mm + 0.25 * dy_mm
        sub = _rasterize_board_copper_fill(
            board, layer_names, xs_2x, ys_2x, 0.5 * dx_mm, 0.5 * dy_mm, None
        )
        fill = sub.reshape(len(layer_names), ny, 2, nx, 2).mean(axis=(2, 4))
    else:
        acc = np.zeros((len(layer_names), ny, nx), dtype=np.float64)
        for oy in (-0.25, 0.25):
            ys_sub = y_coords_mm + oy * dy_mm
            for ox in (-0.25, 0.25):
                xs_sub = x_coords_mm + ox * dx_mm
                acc += _rasterize_board_copper_fill(
                    board, layer_names, xs_sub, ys_sub, 0.5 * dx_mm, 0.5 * dy_mm, None
                )
        fill = acc * 0.25
    if solved_copper:
        for result in solved_copper.values():
            if (
                result.layer_names != layer_names
                or result.dx_mm != dx_mm
                or result.dy_mm != dy_mm
                or not np.array_equal(result.x_coords_mm, x_coords_mm)
                or not np.array_equal(result.y_coords_mm, y_coords_mm)
            ):
                raise ValueError("Thermal and electrical lattices must coincide.")
            fraction = result.conductance_scale
            np.maximum(
                fill,
                result.copper_mask
                if fraction is None
                else np.where(result.copper_mask, np.minimum(fraction, 1.0), 0.0),
                out=fill,
            )
    return np.clip(fill, 0.0, 1.0)


def compute_board_outline_and_edge(
    board: BoardGeometry,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(board_area_fraction, edge_perimeter_m)` on `(ny, nx)` from `board.outline`."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    poly: BaseGeometry | None = None
    if board.outline and len(board.outline.exterior_mm) >= 3:
        holes = [h for h in board.outline.cutouts_mm if len(h) >= 3]
        cand = Polygon(board.outline.exterior_mm, holes=holes)
        if not cand.is_valid:
            cand = _extract_polygonal(cand)
        if not cand.is_empty and cand.area > 1.0e-6:
            poly = cand
    if poly is None:
        bbox = board.bounding_box_mm()
        if bbox is not None and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
            bx0, by0, bx1, by1 = bbox
            poly = Polygon([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)])

    if poly is None:
        a_board = np.ones((ny, nx), dtype=np.float64)
        perim_m = 2.0 * mm_to_m(nx * dx_mm + ny * dy_mm)
    else:
        shapely.prepare(poly)
        offs = (np.arange(4, dtype=np.float64) + 0.5) / 4.0 - 0.5
        acc = np.zeros((ny, nx), dtype=np.float64)
        for oy in offs:
            yy = y_coords_mm[:, None] + oy * dy_mm
            for ox in offs:
                xx = x_coords_mm[None, :] + ox * dx_mm
                bx, by = np.broadcast_arrays(xx, yy)
                acc += shapely.contains_xy(poly, bx, by)
        a_board = acc / 16.0
        if float(a_board.sum()) <= 0.0:
            a_board = np.ones((ny, nx), dtype=np.float64)
        perim_m = mm_to_m(float(poly.length))

    tv = np.zeros((ny, nx), dtype=np.float64)
    if nx >= 2:
        gx = np.abs(a_board[:, 1:] - a_board[:, :-1]) * dy_mm
        tv[:, :-1] += 0.5 * gx * (a_board[:, :-1] > 0.0)
        tv[:, 1:] += 0.5 * gx * (a_board[:, 1:] > 0.0)
    if ny >= 2:
        gy = np.abs(a_board[1:, :] - a_board[:-1, :]) * dx_mm
        tv[:-1, :] += 0.5 * gy * (a_board[:-1, :] > 0.0)
        tv[1:, :] += 0.5 * gy * (a_board[1:, :] > 0.0)
    tv[:, 0] += a_board[:, 0] * dy_mm
    tv[:, -1] += a_board[:, -1] * dy_mm
    tv[0, :] += a_board[0, :] * dx_mm
    tv[-1, :] += a_board[-1, :] * dx_mm
    tv_sum = float(tv.sum())
    edge_perim_m = tv * (perim_m / tv_sum) if tv_sum > 0.0 else np.zeros((ny, nx), dtype=np.float64)
    return a_board, edge_perim_m


def extract_board_thermal_vias(board: BoardGeometry) -> list[ThermalViaSpec]:
    """Extract all board vias + soldered through-hole component barrels as `ThermalViaSpec`s."""
    cu_layers = board.copper_layers()
    if len(cu_layers) < 2:
        return []
    top_name = cu_layers[0].name
    bot_name = cu_layers[-1].name
    layer_set = {l.name for l in cu_layers}

    out: list[ThermalViaSpec] = []
    tol = 0.05
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def _bucket(x: float, y: float) -> tuple[int, int]:
        return math.floor(x / tol), math.floor(y / tol)

    for v in board.vias:
        if v.start_layer not in layer_set or v.end_layer not in layer_set:
            continue
        fill_k = max(float(v.fill_k_w_per_mk), 55.0 if v.is_tht_pad else 0.0)
        out.append(
            ThermalViaSpec(
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                drill_mm=float(v.drill_mm),
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                plating_m=float(v.plating_m),
                fill_k_w_per_mk=fill_k,
                count=1,
            )
        )
        buckets.setdefault(_bucket(v.x_mm, v.y_mm), []).append((v.x_mm, v.y_mm))

    for pad in board.pads:
        if not pad.is_conductive or pad.drill_mm <= 0.0 or not pad.plated:
            continue
        bi, bj = _bucket(pad.x_mm, pad.y_mm)
        if any(
            abs(pad.x_mm - vx) < tol and abs(pad.y_mm - vy) < tol
            for u in (bi - 1, bi, bi + 1)
            for w in (bj - 1, bj, bj + 1)
            for vx, vy in buckets.get((u, w), ())
        ):
            continue
        out.append(
            ThermalViaSpec(
                x_mm=float(pad.x_mm),
                y_mm=float(pad.y_mm),
                drill_mm=float(pad.drill_mm),
                start_layer=top_name,
                end_layer=bot_name,
                plating_m=20.0e-6,
                fill_k_w_per_mk=55.0 if pad.refdes else 0.0,
                count=1,
            )
        )
        buckets.setdefault((bi, bj), []).append((pad.x_mm, pad.y_mm))
    return out


def extract_board_end_heat_sinks(board: BoardGeometry) -> list[BoardHeatSinkSpec]:
    """Extract Robin thermal conductances to ambient/host for external connectors, headers, and mounts."""
    cu_layers = board.copper_layers()
    if not cu_layers:
        return []
    layer_set = {l.name for l in cu_layers}
    multilayer_tokens = frozenset({"multi-layer", "multilayer", "multi", "all", "through", "tht"})
    comp_map = {c.refdes: c for c in board.components if c.refdes}
    pads_by_ref: dict[str, list[Any]] = {}
    free_mount_pads: list[Any] = []
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
        elif pad.drill_mm >= 2.0:
            free_mount_pads.append(pad)

    sinks: list[BoardHeatSinkSpec] = []
    for ref, pads in sorted(pads_by_ref.items()):
        comp = comp_map.get(ref)
        if comp is not None and comp.dnp:
            continue
        fp = ((comp.footprint_name or comp.footprint) if comp is not None else "").strip()
        val = (comp.value if comp is not None else "").strip()
        meta = f"{fp} {val}"

        is_mtg = bool(_MTG_REF_RE.match(ref) or _MTG_FP_RE.search(meta))
        is_usb = not is_mtg and bool(
            _USB_REF_RE.match(ref)
            or (_USB_FP_RE.search(meta) and not _NON_SINK_REF_RE.match(ref))
        )
        is_conn = (
            not is_mtg
            and not is_usb
            and not _NON_SINK_REF_RE.match(ref)
            and bool(_CONN_REF_RE.match(ref) or _CONN_FP_RE.search(meta))
        )
        if not (is_mtg or is_usb or is_conn):
            continue

        if is_usb:
            shield_pads: list[Any] = []
            pwr_pads: list[Any] = []
            sig_pads: list[Any] = []
            for pad in pads:
                if not pad.is_conductive:
                    continue
                area = max(float(pad.width_mm), 0.2) * max(float(pad.height_mm), 0.2)
                is_ml = pad.layer not in layer_set and (
                    pad.drill_mm > 0.0 or pad.layer.strip().lower() in multilayer_tokens
                )
                pin_u = str(pad.pin or "").strip().upper()
                if is_ml or (
                    area >= 3.0
                    and pin_u in {"S", "SH", "SHIELD", "SHELL", "0", "5", "6", "MH1", "MH2", "G"}
                ):
                    shield_pads.append((pad, is_ml))
                else:
                    net_info = board.nets.get(pad.net)
                    net_u = (pad.net or "").upper()
                    if (
                        (net_info is not None and (net_info.is_ground or net_info.is_power))
                        or "GND" in net_u
                        or "VBUS" in net_u
                        or "5V" in net_u
                    ):
                        pwr_pads.append((pad, is_ml))
                    else:
                        sig_pads.append((pad, is_ml))

            for group, g_each, g_cap in (
                (shield_pads, 0.026, 0.065),
                (pwr_pads, 0.0065, 0.022),
                (sig_pads, 0.0025, 0.015),
            ):
                if not group:
                    continue
                g_pad = min(g_each, g_cap / float(len(group)))
                for pad, is_ml in group:
                    sinks.append(
                        BoardHeatSinkSpec(
                            name=f"{ref}.{pad.pin}",
                            region=(
                                float(pad.x_mm),
                                float(pad.y_mm),
                                max(float(pad.width_mm), 0.5),
                                max(float(pad.height_mm), 0.5),
                            ),
                            conductance_w_per_k=g_pad,
                            layer=None
                            if is_ml
                            else (pad.layer if pad.layer in layer_set else cu_layers[0].name),
                        )
                    )
        elif is_mtg:
            for pad in pads:
                g_pad = 0.018 if (pad.plated and pad.drill_mm >= 1.8) else 0.004
                w_m = max(float(pad.width_mm), float(pad.drill_mm), 1.0)
                h_m = max(float(pad.height_mm), float(pad.drill_mm), 1.0)
                is_ml = pad.layer not in layer_set
                sinks.append(
                    BoardHeatSinkSpec(
                        name=f"{ref}.{pad.pin}",
                        region=(float(pad.x_mm), float(pad.y_mm), w_m, h_m),
                        conductance_w_per_k=g_pad,
                        layer=None if is_ml else pad.layer,
                    )
                )
        else:
            raw_items: list[tuple[Any, bool, float]] = []
            has_heavy = False
            for pad in pads:
                if not pad.is_conductive:
                    continue
                area = max(float(pad.width_mm), 0.2) * max(float(pad.height_mm), 0.2)
                is_ml = pad.layer not in layer_set and (
                    pad.drill_mm > 0.0 or pad.layer.strip().lower() in multilayer_tokens
                )
                if pad.drill_mm >= 1.5 or area >= 6.0:
                    g_raw = 0.010
                    has_heavy = True
                elif pad.drill_mm >= 0.7 or area >= 2.0:
                    g_raw = 0.0025
                else:
                    g_raw = 0.0012
                raw_items.append((pad, is_ml, g_raw))
            if not raw_items:
                continue
            tot_raw = sum(item[2] for item in raw_items)
            cap = 0.100 if has_heavy else 0.060
            scale = min(1.0, cap / tot_raw) if tot_raw > 0.0 else 1.0
            for pad, is_ml, g_raw in raw_items:
                sinks.append(
                    BoardHeatSinkSpec(
                        name=f"{ref}.{pad.pin}",
                        region=(
                            float(pad.x_mm),
                            float(pad.y_mm),
                            max(float(pad.width_mm), 0.5),
                            max(float(pad.height_mm), 0.5),
                        ),
                        conductance_w_per_k=g_raw * scale,
                        layer=None
                        if is_ml
                        else (pad.layer if pad.layer in layer_set else cu_layers[0].name),
                    )
                )

    for idx, pad in enumerate(free_mount_pads):
        g_pad = 0.018 if pad.plated else 0.004
        w_m = max(float(pad.width_mm), float(pad.drill_mm), 1.0)
        h_m = max(float(pad.height_mm), float(pad.drill_mm), 1.0)
        sinks.append(
            BoardHeatSinkSpec(
                name=f"MH_FREE_{idx + 1}",
                region=(float(pad.x_mm), float(pad.y_mm), w_m, h_m),
                conductance_w_per_k=g_pad,
                layer=None,
            )
        )
    return sinks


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
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
    discretization: BoardDiscretization | None = None,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    roi_bc_mode: RoiBcMode = "flux_matched",
    max_rois: int = 3,
    on_cold_dc: Callable[[DcIr25DResult], None] | None = None,
) -> CoupledElectroThermal25DResult:
    """Run bidirectionally coupled 2.5D electro-thermal solve directly on a BoardGeometry.

    Integrates component package heat dissipation from `intent.devices` and/or `device_powers`,
    supports per-component/pin `sink_currents` / `sink_weights`, and caches rasterized copper
    masks, via stencils, and FVM topology across fixed-point iterations (`use_cache=True`).
    Both on_cold_dc and the scoped cold_dc event borrow the same read-only-by-contract
    first DC solution, before board fill or thermal matrix assembly.
    """
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")
    check_solver_cancelled()

    if refine_hotspots and roi_bc_mode != "schur" and not coupled_roi and contact_calibration:
        raise ValueError("Calibrated ROI requires roi_bc_mode='schur'.")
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

    # Thermal spreading and convection occur across the entire PCB, not just the
    # bounding box of the solved power net. Default to the full board bounding box
    # whenever the caller did not specify explicit bounds or a shared discretization.
    eff_bounds_mm = bounds_mm
    eff_dx_mm = dx_mm
    eff_dy_mm = dy_mm
    if eff_bounds_mm is None and discretization is None:
        board_bbox = board.bounding_box_mm()
        if board_bbox is not None:
            bx0, by0, bx1, by1 = board_bbox
            if board.outline and board.outline.exterior_mm:
                eff_bounds_mm = (bx0, by0, bx1, by1)
            else:
                pad_mm = max(float(dx_mm), float(dy_mm))
                eff_bounds_mm = (bx0 - pad_mm, by0 - pad_mm, bx1 + pad_mm, by1 + pad_mm)
            n_cu_layers = len(board.copper_layers())
            if n_cu_layers >= 6 and eff_dx_mm > 0.0 and eff_dy_mm > 0.0:
                cap_cells = min(max_grid_cells, 500_000)
                if cap_cells >= n_cu_layers * 9:
                    span_x = max(0.0, eff_bounds_mm[2] - eff_bounds_mm[0])
                    span_y = max(0.0, eff_bounds_mm[3] - eff_bounds_mm[1])
                    while True:
                        est_nx = math.ceil(span_x / eff_dx_mm + 2 - 1e-9)
                        est_ny = math.ceil(span_y / eff_dy_mm + 2 - 1e-9)
                        est_cells = n_cu_layers * est_nx * est_ny
                        if est_cells <= cap_cells:
                            break
                        scale = 1.02 * math.sqrt(est_cells / cap_cells)
                        eff_dx_mm *= scale
                        eff_dy_mm *= scale

    ir_model: CachedDCIRModel | None = None
    uncached_deep_stack = discretization is None and len(board.copper_layers()) >= 6
    if use_cache:
        ir_model = CachedDCIRModel.from_board(
            board=board,
            net=net,
            sources=sources,
            discretization=discretization,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_mm=eff_dx_mm,
            dy_mm=eff_dy_mm,
            bounds_mm=eff_bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            use_cut_cells=not uncached_deep_stack,
        )
        if roi_bc_mode == "schur" and coupled_roi is None:
            coupled_roi = CoupledRoiConfig.from_spacing(
                ir_model.dx_mm, ir_model.dy_mm, roi_dx_mm, max_rois=max_rois,
            )
        ir_cold = ir_model.solve_with_temperature(
            temp_c=ambient_temp_c, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
        )
    else:
        ir_cold = solve_dc_ir_from_board(
            board=board,
            net=net,
            sources=sources,
            discretization=discretization,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_mm=eff_dx_mm,
            dy_mm=eff_dy_mm,
            bounds_mm=eff_bounds_mm,
            temp_c=ambient_temp_c,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            roi_bc_mode=roi_bc_mode, roi_dx_mm=roi_dx_mm, max_rois=max_rois,
            coupled_roi=coupled_roi, contact_calibration=contact_calibration,
        )
        if roi_bc_mode == "schur" and coupled_roi is None:
            coupled_roi = CoupledRoiConfig.from_spacing(
                ir_cold.dx_mm, ir_cold.dy_mm, roi_dx_mm, max_rois=max_rois,
            )

    check_solver_cancelled()
    if on_cold_dc is not None:
        on_cold_dc(ir_cold)
    if current_progressive_tracker() is not None or on_cold_dc is not None:
        emit_solver_event("cold_dc", ir_cold)
        record_progress_hook("cold_dc", ir_cold.active_cell_count)
    check_solver_cancelled()

    grid_bounds = (
        float(ir_cold.x_coords_mm[0] - 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[0] - 0.5 * ir_cold.dy_mm),
        float(ir_cold.x_coords_mm[-1] + 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[-1] + 0.5 * ir_cold.dy_mm),
    )

    can_share_thermal = bool(
        use_cache
        and discretization is not None
        and not getattr(discretization, "use_cut_cells", True)
        and hasattr(discretization, "get_or_build_thermal_model")
    )

    if discretization is not None:
        if can_share_thermal:
            if (
                ir_cold.dx_mm != discretization.dx_mm
                or ir_cold.dy_mm != discretization.dx_mm
                or not np.array_equal(ir_cold.x_coords_mm, discretization.x_coords_mm)
                or not np.array_equal(ir_cold.y_coords_mm, discretization.y_coords_mm)
            ):
                raise ValueError("Thermal and electrical lattices must coincide.")
            board_fill = discretization.board_copper_fill(None)
        else:
            board_fill = discretization.board_copper_fill({net: ir_cold})
    else:
        board_fill = _rasterize_board_copper_fill(
            board,
            ir_cold.layer_names,
            ir_cold.x_coords_mm,
            ir_cold.y_coords_mm,
            ir_cold.dx_mm,
            ir_cold.dy_mm,
            {net: ir_cold},
        )

    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(board.vias) + list(
        extra_thermal_vias
    )
    z_map = _board_layer_z_positions_mm(
        board, default_board_thickness_mm=default_board_thickness_mm
    )
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in all_heat_sources))
    eff_mats = materials = (materials or default_thermal_material_props()).with_coatings(board)
    layer_k_map = _extract_stackup_layer_thermal_k(board, ir_cold.layer_names, eff_mats)

    def _build_th_model() -> CachedThermalModel:
        th_layers_local = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=board_fill[i],
                z_mm=z_map.get(name, z_val),
                k_cu_w_per_mk=layer_k_map.get(name, (None, None, None))[0],
                k_diel_xy_w_per_mk=layer_k_map.get(name, (None, None, None))[1],
                k_diel_z_w_per_mk=layer_k_map.get(name, (None, None, None))[2],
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
        return CachedThermalModel.from_specs(
            layers=th_layers_local,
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

    th_solve_lock: threading.Lock | None = None
    th_layers: list[ThermalLayerSpec] = []
    if not use_cache:
        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=board_fill[i],
                z_mm=z_map.get(name, z_val),
                k_cu_w_per_mk=layer_k_map.get(name, (None, None, None))[0],
                k_diel_xy_w_per_mk=layer_k_map.get(name, (None, None, None))[1],
                k_diel_z_w_per_mk=layer_k_map.get(name, (None, None, None))[2],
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
        th_model: CachedThermalModel | None = None
    elif can_share_thermal and discretization is not None:
        mats_key = replace(
            eff_mats,
            edge_clamps=tuple(
                (
                    tuple(c.start_mm),
                    tuple(c.end_mm),
                    float(c.strip_width_mm),
                    float(c.temperature_c),
                )
                for c in eff_mats.edge_clamps
            ),
        )
        hs_key = tuple(
            (
                hs.name,
                hs.layer,
                float(hs.power_w),
                hs.theta_jb_c_per_w,
                hs.theta_jc_c_per_w,
                hs.heatsink_rth_c_per_w,
                hs.tj_max_c,
                hs.body_area_mm2,
                hs.theta_ja_c_per_w,
                hs.jesd51_footprint_coupling,
                hs.leadframe_kt_w_per_k,
                hs.region if isinstance(hs.region, tuple) else id(hs.region),
                hs.epad_region if isinstance(hs.epad_region, tuple) else id(hs.epad_region),
            )
            for hs in all_heat_sources
        )
        ev_key = tuple(
            (
                float(tv.x_mm),
                float(tv.y_mm),
                float(tv.drill_mm),
                tv.start_layer,
                tv.end_layer,
                float(tv.plating_m),
                float(tv.fill_k_w_per_mk),
                int(tv.count),
            )
            for tv in (_coerce_thermal_via(v) for v in extra_thermal_vias)
        )
        th_cache_key = (
            ir_cold.layer_names,
            tuple(float(t) for t in ir_cold.layer_thicknesses_m),
            tuple(float(z) for z in ir_cold.layer_z_mm),
            float(ir_cold.dx_mm),
            float(ir_cold.dy_mm),
            float(ir_cold.x_coords_mm[0]) if len(ir_cold.x_coords_mm) else 0.0,
            float(ir_cold.y_coords_mm[0]) if len(ir_cold.y_coords_mm) else 0.0,
            len(ir_cold.x_coords_mm),
            len(ir_cold.y_coords_mm),
            float(ambient_temp_c),
            float(default_board_thickness_mm),
            mats_key,
            hs_key,
            ev_key,
            str(solver),
        )
        th_model, th_solve_lock = discretization.get_or_build_thermal_model(
            th_cache_key, _build_th_model
        )
    else:
        th_model = _build_th_model()

    def _maybe_attach_roi(ir_final: DcIr25DResult, t_final: np.ndarray) -> None:
        if not refine_hotspots or coupled_roi is not None:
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
            bc_mode=roi_bc_mode,
            max_rois=max_rois,
            temp_c=t_final,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )

    cold_dc = dc_reference(ir_cold)
    temp_field = np.full_like(ir_cold.voltage_v, float(ambient_temp_c), dtype=np.float64)
    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []
    last_ir = ir_cold
    last_th: Thermal25DResult | None = None

    for step in range(1, max_iter + 1):
        check_solver_cancelled()
        if step == 1:
            ir_res = ir_cold
        elif ir_model is not None:
            ir_res = ir_model.solve_with_temperature(
                temp_c=temp_field, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )
        else:
            ir_res = solve_dc_ir_from_board(
                discretization=discretization,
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
                bounds_mm=grid_bounds if discretization is None else None,
                temp_c=temp_field,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                auto_coarsen=False,
                solver=solver,
                ignore_disconnected_sinks=ignore_disconnected_sinks,
                coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )

        if th_model is not None:
            # Exact M-matrix monotone upper bound on large grids: when temperature-induced Joule
            # power perturbation |dP_i| <= eta * P_prev_i everywhere (and no fixed edge clamps),
            # ||T_new - T_prev||_inf <= eta * peak_temp_rise_c_prev is guaranteed mathematically.
            skip_th_solve = False
            if (
                step >= 2
                and last_th is not None
                and th_model.n_grid >= 50_000
                and not eff_mats.edge_clamps
                and last_th.peak_temp_rise_c >= 0.0
            ):
                prev_tot_p = th_model.device_power_map_w + last_ir.joule_power_map_w
                dp_abs = np.abs(ir_res.joule_power_map_w - last_ir.joule_power_map_w)
                max_prev_p = float(np.max(prev_tot_p, initial=0.0))
                major = (prev_tot_p > max(1e-30, 1e-9 * max_prev_p)) & (dp_abs > 0.0)
                minor_q = float(np.sum(dp_abs[~major]))
                eta = (
                    float(np.max(dp_abs[major] / prev_tot_p[major]))
                    if np.any(major)
                    else 0.0
                )
                # 1D insulated-column M-matrix upper bound for residual micro-watt floor cells:
                h_min = max(
                    min(eff_mats.h_conv_top_w_per_m2k, eff_mats.h_conv_bottom_w_per_m2k),
                    1.0,
                )
                r_1d_max = (
                    mm_to_m(max(default_board_thickness_mm, 0.1))
                    / (max(eff_mats.k_fr4_z_w_per_mk, 0.05) * th_model.cell_area_m2)
                    + 1.0 / (h_min * th_model.cell_area_m2)
                )
                if eta * last_th.peak_temp_rise_c + minor_q * r_1d_max <= 0.25 * tol_c:
                    th_res = last_th
                    skip_th_solve = True
            if not skip_th_solve:
                if th_solve_lock is not None:
                    with th_solve_lock:
                        th_res = th_model.solve_with_joule(
                            joule_power_map_w=ir_res.joule_power_map_w,
                            initial_temp_c=temp_field,
                            top_n_hotspots=top_n_hotspots,
                        )
                else:
                    th_res = th_model.solve_with_joule(
                        joule_power_map_w=ir_res.joule_power_map_w,
                        initial_temp_c=temp_field,
                        top_n_hotspots=top_n_hotspots,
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
        _report_iteration(step, max_iter, raw_diff, tol_c)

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
                cold_dc=cold_dc,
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
                cold_dc=cold_dc,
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
        cold_dc=cold_dc,
    )
