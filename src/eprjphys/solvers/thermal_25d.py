"""2.5D anisotropic multi-layer PCB thermal and coupled electro-thermal FVM solver."""

from __future__ import annotations

import copy
import math
import os
import re
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import wraps
from typing import Any, Literal

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csr_matrix, diags
from scipy.sparse.csgraph import connected_components as _connected_components
from scipy.sparse.linalg import LinearOperator as _LinearOperator
from scipy.sparse.linalg import cg as _scipy_cg
from scipy.sparse.linalg import splu as _scipy_splu
from shapely.geometry import Point, Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.dc_precheck import dc_reference
from eprjphys.core.intent import DevicePowerIntent, PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry, Pad, ThermalEdgeClamp, Via
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.progressive import current_progressive_tracker, emit_solver_event
from eprjphys.core.stackup_presets import (
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
)
from eprjphys.core.thermal_packages import (
    get_package_template,
    match_package_template,
    resolve_component_thermal_spec,
)
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.core.units import (
    STEFAN_BOLTZMANN as STEFAN_BOLTZMANN,
)
from eprjphys.solvers.collision_3d import (
    BoardSurface3D,
    Solid3D,
    check_solid_manifold,
    solid_exterior_area_mm2,
)
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    _CachedSpdFactorSolver,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
    solve_roi_refined_ir,
)
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig, RoiBcMode
from eprjphys.solvers.electro_thermal import is_electro_thermal_diverging
from eprjphys.solvers.field_operator import branch_terms
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.mesh_geometry import (
    board_layer_z_positions_mm,
    extract_polygonal,
    is_multilayer_pad,
    polygon_cell_areas,
    rasterize_board_copper_fill,
    terminal_to_mask,
    to_polygon_geom,
)
from eprjphys.solvers.parallel_linalg import (
    _BuiltinSchurStencilHierarchy,
    _extract_3d_stencil_arrays,
    _is_nested_pool_context,
    _ModelStateLock,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.raster_ops import geometry_map
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_CONTACT_TOL_MM,
    DEFAULT_MAX_SOLID_VOXELS,
    DEFAULT_MAX_TOTAL_VOXELS,
    DEFAULT_MAX_VOXELS_PER_SOLID,
    FACE_ORIENT_DOWN,
    FACE_ORIENT_UP,
    K_ALUMINUM_W_PER_MK,
    RHO_CP_ALUMINUM_J_PER_M3K,
    RHO_CP_PACKAGE_J_PER_M3K,
    AirGapSpec,
    Solid3DThermalResult,
    Solid3DThermalSpec,
    SolidGroupRecord,
    ThermalInterfaceSpec,
    ThermalSolid3DSpec,
    VoxelSolidMesh,
    build_air_gap_couplings,
    build_parametric_heatsink_solid,
    build_solid_junction_couplings,
    build_solid_pcb_couplings,
    ingest_solid_3d_groups,
    voxelize_solid_spec,
)
from eprjphys.solvers.thermal_escape import compute_epad_via_wick_fraction
from eprjphys.solvers.thermal_linear import (
    MIB,
    GridFactor,
    amg_block_preconditioner,
    direct_fits,
    port_panel_width,
    solve_panel,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents, via_barrel_area_m2

_polygon_cell_areas = polygon_cell_areas
_rasterize_board_copper_fill = rasterize_board_copper_fill

CELSIUS_TO_KELVIN: float = 273.15
GRAVITY_M_PER_S2: float = 9.80665
RHO_CP_CU_J_PER_M3K: float = 3.45e6  # J / (m^3 * K)
RHO_CP_FR4_J_PER_M3K: float = 1.60e6  # J / (m^3 * K)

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


class _DefaultFilm(float):
    """Mark a default coefficient through dataclasses.replace; explicit floats always win."""


@dataclass(frozen=True, slots=True)
class ThermalMaterialProps:
    """Anisotropic PCB material and surface boundary thermal properties."""

    k_cu_w_per_mk: float = COPPER_THERMAL_K_W_PER_MK
    k_fr4_xy_w_per_mk: float = FR4_THERMAL_K_XY_W_PER_MK
    k_fr4_z_w_per_mk: float = FR4_THERMAL_K_Z_W_PER_MK
    h_conv_top_w_per_m2k: float = _DefaultFilm(10.0)
    h_conv_bottom_w_per_m2k: float = _DefaultFilm(8.0)
    emissivity: float = 0.85
    include_radiation: bool = True
    radiation_sink_temp_c: float | None = None
    # Opt-in physically grounded free-air natural convection h(dT, L) evaluated per surface cell
    # from the local temperature rise (see `ipc2152_natural_convection_h`). When disabled the
    # constant `h_conv_*` coefficients above are used unchanged.
    use_temp_dependent_convection: bool = False
    # Forced flow: streamwise length (m). Natural: A/P horizontal, height vertical.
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
    # Opt-in external isothermal plate correlations (see pcb_*_convection_h).
    small_board_convection: bool = False
    _coated_signature: tuple[tuple[int, str, float, float, float], ...] | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self):
        if self.airflow_side not in {"both", "top", "bottom"}:
            raise ValueError(
                f"Unsupported airflow_side {self.airflow_side!r}; expected 'both', 'top', or 'bottom'."
            )
        for attr in ("forced_h_conv_top_override_w_per_m2k", "forced_h_conv_bottom_override_w_per_m2k"):
            val = getattr(self, attr)
            if val is not None and (not math.isfinite(val) or val < 0.0):
                raise ValueError(f"{attr} must be a nonnegative finite number.")
        for attr in ("h_conv_top_w_per_m2k", "h_conv_bottom_w_per_m2k"):
            val = getattr(self, attr)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"{attr} must be a nonnegative finite number.")
        if self.radiation_sink_temp_c is not None:
            t_rad = float(self.radiation_sink_temp_c)
            if not math.isfinite(t_rad) or t_rad <= -CELSIUS_TO_KELVIN:
                raise ValueError(
                    "radiation_sink_temp_c must be finite and above absolute zero."
                )
        if self.airflow_m_per_s is not None and (
            not math.isfinite(self.airflow_m_per_s)
            or self.airflow_m_per_s < 0
            or self.use_temp_dependent_convection
        ):
            raise ValueError("Use either nonnegative forced air or natural convection")

        for side, still in (("top", 10.), ("bottom", 8.)):
            attr = f"h_conv_{side}_w_per_m2k"
            if isinstance(getattr(self, attr), _DefaultFilm):
                moving = (self.airflow_m_per_s or 0.) > 0 and not self.small_board_convection
                h = 10 + 3.8*self.airflow_m_per_s if moving and self.airflow_side in (side, "both") else still
                object.__setattr__(self, attr, _DefaultFilm(h))

    def with_coatings(self, board):
        copper = board.copper_layers()
        if not copper:
            return self
        sig = tuple(
            (
                int(layer.index),
                str(layer.kind),
                float(layer.thickness_m),
                float(layer.coverage),
                float(
                    layer.thermal_k_z_w_per_mk
                    or (0.25 if layer.kind == "solder_mask" else 0.2)
                ),
            )
            for layer in board.stackup
            if layer.kind in {"solder_mask", "silkscreen"}
        )
        if not sig or self._coated_signature == sig:
            return self
        resistance = [self.coating_top_m2k_per_w, self.coating_bottom_m2k_per_w]
        for idx, _kind, thick, cov, k in sig:
            side = int(idx > copper[0].index)
            resistance[side] += thick * cov / k
        return replace(
            self,
            coating_top_m2k_per_w=resistance[0],
            coating_bottom_m2k_per_w=resistance[1],
            _coated_signature=sig,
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


def build_thermal_material_props(
    *,
    board: BoardGeometry | None = None,
    ambient_temp_c: float = 25.0,
    convection: str = "horizontal",
    airflow_m_per_s: float | None = None,
    airflow_side: str = "both",
    airflow_char_length_mm: float | None = None,
    h_conv_top_w_per_m2k: float | None = None,
    h_conv_bottom_w_per_m2k: float | None = None,
    radiation: bool = True,
    emissivity: float = 0.85,
    radiation_sink_temp_c: float | None = None,
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    small_board_convection: bool = True,
    edge_cooling: bool = True,
    board_dims_mm: tuple[float, float] | None = None,
    board_area_m2: float | None = None,
    board_perimeter_m: float | None = None,
    base: ThermalMaterialProps | None = None,
) -> ThermalMaterialProps:
    """Unified ThermalMaterialProps constructor shared by thermal workbench and rail analysis."""
    amb = float(ambient_temp_c)
    if not math.isfinite(amb) or amb <= -CELSIUS_TO_KELVIN:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    eps = float(emissivity)
    if not math.isfinite(eps) or not (0.0 <= eps <= 1.0):
        raise ValueError("emissivity must be within [0.0, 1.0].")
    rad_sink: float | None = None
    if radiation_sink_temp_c is not None:
        rad_sink = float(radiation_sink_temp_c)
        if not math.isfinite(rad_sink) or rad_sink < -270.0:
            raise ValueError("radiation_sink_temp_c must be finite and >= -270.0 C.")
    if airflow_side not in {"both", "top", "bottom"}:
        raise ValueError(
            f"Unsupported airflow_side {airflow_side!r}; expected 'both', 'top', or 'bottom'."
        )

    mode = str(convection or "horizontal").strip().lower()
    if mode not in {"horizontal", "vertical", "forced", "constant", "vacuum"}:
        raise ValueError(
            f"Unsupported convection mode {convection!r}; expected "
            "'horizontal', 'vertical', 'forced', 'constant', or 'vacuum'."
        )

    props = base if base is not None else default_thermal_material_props()
    clamps = tuple(edge_clamps) if edge_clamps else props.edge_clamps
    char_len_m: float | None = None
    if airflow_char_length_mm is not None:
        char_mm = float(airflow_char_length_mm)
        if not math.isfinite(char_mm) or char_mm <= 0.0:
            raise ValueError("airflow_char_length_mm must be positive and finite.")
        char_len_m = char_mm * 1.0e-3

    if mode == "vacuum":
        built = replace(
            props,
            h_conv_top_w_per_m2k=0.0,
            h_conv_bottom_w_per_m2k=0.0,
            use_temp_dependent_convection=False,
            small_board_convection=False,
            convection_orientation="horizontal",
            convection_char_length_m=char_len_m,
            airflow_m_per_s=None,
            airflow_side="both",
            forced_h_conv_top_override_w_per_m2k=None,
            forced_h_conv_bottom_override_w_per_m2k=None,
            include_radiation=bool(radiation),
            emissivity=eps,
            radiation_sink_temp_c=rad_sink,
            edge_clamps=clamps,
        )
    elif mode == "constant":
        h_top = (
            float(h_conv_top_w_per_m2k)
            if h_conv_top_w_per_m2k is not None
            else props.h_conv_top_w_per_m2k
        )
        h_bot = (
            float(h_conv_bottom_w_per_m2k)
            if h_conv_bottom_w_per_m2k is not None
            else props.h_conv_bottom_w_per_m2k
        )
        if not (math.isfinite(h_top) and h_top >= 0.0 and math.isfinite(h_bot) and h_bot >= 0.0):
            raise ValueError("Constant h_conv_top/bottom_w_per_m2k must be nonnegative finite.")
        built = replace(
            props,
            h_conv_top_w_per_m2k=h_top,
            h_conv_bottom_w_per_m2k=h_bot,
            use_temp_dependent_convection=False,
            small_board_convection=False,
            convection_orientation="horizontal",
            convection_char_length_m=char_len_m,
            airflow_m_per_s=None,
            airflow_side="both",
            forced_h_conv_top_override_w_per_m2k=None,
            forced_h_conv_bottom_override_w_per_m2k=None,
            include_radiation=bool(radiation),
            emissivity=eps,
            radiation_sink_temp_c=rad_sink,
            edge_clamps=clamps,
        )
    elif mode in {"horizontal", "vertical"}:
        if char_len_m is None and not edge_cooling and mode == "horizontal":
            if (
                board_area_m2 is not None
                and board_perimeter_m is not None
                and board_area_m2 > 0.0
                and board_perimeter_m > 0.0
            ):
                char_len_m = float(board_area_m2) / float(board_perimeter_m)
            elif (
                board_dims_mm is not None
                and board_dims_mm[0] > 0.0
                and board_dims_mm[1] > 0.0
            ):
                w_m = mm_to_m(float(board_dims_mm[0]))
                h_m = mm_to_m(float(board_dims_mm[1]))
                char_len_m = max((w_m * h_m) / (2.0 * (w_m + h_m)), 1.0e-4)
        built = replace(
            props,
            use_temp_dependent_convection=True,
            small_board_convection=bool(small_board_convection),
            convection_orientation=mode,
            convection_char_length_m=char_len_m,
            airflow_m_per_s=None,
            airflow_side="both",
            forced_h_conv_top_override_w_per_m2k=None,
            forced_h_conv_bottom_override_w_per_m2k=None,
            include_radiation=bool(radiation),
            emissivity=eps,
            radiation_sink_temp_c=rad_sink,
            edge_clamps=clamps,
        )
    else:
        speed = float(airflow_m_per_s) if airflow_m_per_s is not None else None
        if speed is not None and (not math.isfinite(speed) or speed < 0.0):
            raise ValueError("airflow_m_per_s must be finite and nonnegative.")
        h_top_ov = (
            float(h_conv_top_w_per_m2k) if h_conv_top_w_per_m2k is not None else None
        )
        h_bot_ov = (
            float(h_conv_bottom_w_per_m2k) if h_conv_bottom_w_per_m2k is not None else None
        )
        if speed is None and h_top_ov is None and h_bot_ov is None:
            raise ValueError(
                "Forced convection requires airflow_m_per_s or an h_conv_top/bottom override."
            )
        built = replace(
            props,
            use_temp_dependent_convection=False,
            small_board_convection=bool(small_board_convection),
            convection_orientation="horizontal",
            convection_char_length_m=char_len_m,
            airflow_m_per_s=speed,
            airflow_side=airflow_side,
            forced_h_conv_top_override_w_per_m2k=h_top_ov,
            forced_h_conv_bottom_override_w_per_m2k=h_bot_ov,
            include_radiation=bool(radiation),
            emissivity=eps,
            radiation_sink_temp_c=rad_sink,
            edge_clamps=clamps,
        )

    return built.with_coatings(board) if board is not None else built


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
    drill_outline_mm: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class BoardHeatSinkSpec:
    """External connector, pin-header, or mounting-hole Robin thermal conductance to ambient/host."""

    name: str
    region: Any
    conductance_w_per_k: float
    layer: str | None = None
    sink_temp_c: float | None = None


@dataclass(frozen=True, slots=True)
class ChassisContactSpec:
    """Single-face or multi-layer Robin thermal contact to a chassis or cold plate.

    Region may be a rectangle ``(cx, cy, w, h)`` in mm, a circle ``(cx, cy, r)`` in mm,
    a polygon sequence of ``(x, y)`` mm coordinates, or a Shapely geometry.
    Specify exactly one of ``r_tim_m2k_per_w`` (area thermal resistance, giving
    ``h_contact = 1 / r_tim_m2k_per_w``) or lumped ``conductance_w_per_k``.
    """

    name: str
    region: Any
    sink_temp_c: float
    layer: str | None = None
    layers: tuple[str, ...] | None = None
    r_tim_m2k_per_w: float | None = None
    conductance_w_per_k: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(float(self.sink_temp_c)) or float(self.sink_temp_c) <= -CELSIUS_TO_KELVIN:
            raise ValueError(f"Chassis contact {self.name!r} sink_temp_c must be finite and above absolute zero.")
        if self.layers is not None and not isinstance(self.layers, tuple):
            object.__setattr__(self, "layers", tuple(str(layer) for layer in self.layers))
        has_r = self.r_tim_m2k_per_w is not None
        has_g = self.conductance_w_per_k is not None
        if has_r == has_g:
            raise ValueError(
                f"Chassis contact {self.name!r} must specify exactly one of "
                "r_tim_m2k_per_w or conductance_w_per_k."
            )
        if has_r:
            rv = float(self.r_tim_m2k_per_w)  # type: ignore[arg-type]
            if not math.isfinite(rv) or rv <= 0.0:
                raise ValueError(f"Chassis contact {self.name!r} r_tim_m2k_per_w must be positive finite.")
        if has_g:
            gv = float(self.conductance_w_per_k)  # type: ignore[arg-type]
            if not math.isfinite(gv) or gv <= 0.0:
                raise ValueError(f"Chassis contact {self.name!r} conductance_w_per_k must be positive finite.")


def parse_edge_clamp_specs(
    raw_clamps: Sequence[ThermalEdgeClamp | Mapping[str, Any]] | None,
) -> tuple[ThermalEdgeClamp, ...]:
    """Normalize dict or dataclass edge-clamp definitions to `ThermalEdgeClamp` tuples."""
    if not raw_clamps:
        return ()
    out: list[ThermalEdgeClamp] = []
    for item in raw_clamps:
        if isinstance(item, ThermalEdgeClamp):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            raise TypeError(f"Expected ThermalEdgeClamp or mapping, got {type(item).__name__}")
        start = item.get("start_mm")
        end = item.get("end_mm")
        if not isinstance(start, (list, tuple)) or len(start) != 2:
            raise ValueError("edge_clamps[].start_mm must be a 2-element [x, y] coordinate.")
        if not isinstance(end, (list, tuple)) or len(end) != 2:
            raise ValueError("edge_clamps[].end_mm must be a 2-element [x, y] coordinate.")
        width = float(item["strip_width_mm"])
        temp = float(item["temperature_c"])
        if not math.isfinite(width) or width <= 0.0:
            raise ValueError("edge_clamps[].strip_width_mm must be positive finite.")
        if not math.isfinite(temp) or temp < -270.0:
            raise ValueError("edge_clamps[].temperature_c must be finite and >= -270.0 C.")
        raw_layers = item.get("layers")
        layers = tuple(str(x) for x in raw_layers) if raw_layers is not None else None
        out.append(
            ThermalEdgeClamp(
                start_mm=(float(start[0]), float(start[1])),
                end_mm=(float(end[0]), float(end[1])),
                strip_width_mm=width,
                temperature_c=temp,
                layers=layers,
            )
        )
    return tuple(out)


def parse_chassis_contact_specs(
    raw_contacts: Sequence[ChassisContactSpec | Mapping[str, Any]] | None,
) -> tuple[ChassisContactSpec, ...]:
    """Normalize dict or dataclass chassis-contact definitions to `ChassisContactSpec` tuples."""
    if not raw_contacts:
        return ()
    out: list[ChassisContactSpec] = []
    for item in raw_contacts:
        if isinstance(item, ChassisContactSpec):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            raise TypeError(f"Expected ChassisContactSpec or mapping, got {type(item).__name__}")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError("chassis_contacts[].name must be a non-empty string.")
        sink_temp_c = float(item["sink_temp_c"])
        if not math.isfinite(sink_temp_c) or sink_temp_c < -270.0:
            raise ValueError(f"Chassis contact {name!r} sink_temp_c must be finite and >= -270.0 C.")
        region: Any = item.get("region")
        if region is None:
            rect = item.get("rect_mm")
            circ = item.get("circle_mm")
            poly = item.get("polygon_mm")
            n_geom = int(rect is not None) + int(circ is not None) + int(poly is not None)
            if n_geom != 1:
                raise ValueError(
                    f"Chassis contact {name!r} must specify exactly one of "
                    "rect_mm, circle_mm, polygon_mm, or region."
                )
            if rect is not None:
                if len(rect) != 4:
                    raise ValueError(f"Chassis contact {name!r} rect_mm must have 4 elements [cx, cy, w, h].")
                region = tuple(float(v) for v in rect)
            elif circ is not None:
                if len(circ) != 3:
                    raise ValueError(f"Chassis contact {name!r} circle_mm must have 3 elements [cx, cy, r].")
                region = tuple(float(v) for v in circ)
            else:
                if len(poly) < 3:
                    raise ValueError(f"Chassis contact {name!r} polygon_mm must have at least 3 vertices.")
                region = tuple((float(pt[0]), float(pt[1])) for pt in poly)
        raw_layers = item.get("layers")
        layers = tuple(str(x) for x in raw_layers) if raw_layers is not None else None
        layer = str(item["layer"]) if item.get("layer") is not None else None
        r_tim = float(item["r_tim_m2k_per_w"]) if item.get("r_tim_m2k_per_w") is not None else None
        g_val = float(item["conductance_w_per_k"]) if item.get("conductance_w_per_k") is not None else None
        out.append(
            ChassisContactSpec(
                name=name,
                region=region,
                sink_temp_c=sink_temp_c,
                layer=layer,
                layers=layers,
                r_tim_m2k_per_w=r_tim,
                conductance_w_per_k=g_val,
            )
        )
    return tuple(out)


SOLDER_K_SAC305_W_PER_MK: float = 58.0
LEADFRAME_K_COPPER_W_PER_MK: float = 385.0
LEADFRAME_K_ALLOY42_W_PER_MK: float = 15.0
MIN_EFFECTIVE_SOLDER_AREA_FRACTION: float = 0.05

_LEAD_STYLE_DEFAULTS_MM: dict[str, tuple[float, float, float]] = {
    # (lead_length_mm, lead_width_mm, lead_thickness_mm)
    "gull_wing": (1.20, 0.35, 0.15),
    "j_lead": (1.50, 0.40, 0.18),
    "qfn": (0.45, 0.25, 0.20),
}


def compute_solder_resistance_c_per_w(
    pad_area_mm2: float,
    *,
    standoff_mm: float = 0.075,
    solder_k_w_per_mk: float = SOLDER_K_SAC305_W_PER_MK,
    stencil_coverage: float = 0.75,
    void_fraction: float = 0.0,
    via_wick_fraction: float = 0.0,
    min_effective_fraction: float = MIN_EFFECTIVE_SOLDER_AREA_FRACTION,
) -> float:
    """Compute explicit solder joint thermal resistance R_solder (C/W).

    R_solder = h_standoff / (k_solder * A_pad * f_stencil * max((1 - f_void) * (1 - f_wick), floor))
    """
    a_mm2 = float(pad_area_mm2)
    h_mm = float(standoff_mm)
    k_s = float(solder_k_w_per_mk)
    f_st = float(stencil_coverage)
    if not (math.isfinite(a_mm2) and a_mm2 > 0.0):
        raise ValueError("pad_area_mm2 must be positive finite.")
    if not (math.isfinite(h_mm) and h_mm > 0.0):
        raise ValueError("standoff_mm must be positive finite.")
    if not (math.isfinite(k_s) and k_s > 0.0):
        raise ValueError("solder_k_w_per_mk must be positive finite.")
    if not (math.isfinite(f_st) and f_st > 0.0):
        raise ValueError("stencil_coverage must be positive finite.")
    f_v = min(max(float(void_fraction), 0.0), 1.0)
    f_w = min(max(float(via_wick_fraction), 0.0), 1.0)
    floor = max(float(min_effective_fraction), 1.0e-6)
    eff_frac = max((1.0 - f_v) * (1.0 - f_w), floor)
    a_eff_m2 = (a_mm2 * 1.0e-6) * f_st * eff_frac
    return (h_mm * 1.0e-3) / (k_s * a_eff_m2)


def compute_lead_resistance_c_per_w(
    *,
    lead_style: Literal["gull_wing", "j_lead", "qfn"] = "gull_wing",
    leadframe_alloy: Literal["copper", "alloy42"] = "copper",
    leadframe_k_w_per_mk: float | None = None,
    lead_length_mm: float | None = None,
    lead_width_mm: float | None = None,
    lead_thickness_mm: float | None = None,
    pad_area_mm2: float | None = None,
    solder_fillet_rth_c_per_w: float | None = None,
    solder_k_w_per_mk: float = SOLDER_K_SAC305_W_PER_MK,
    solder_standoff_mm: float = 0.075,
    void_fraction: float = 0.0,
    min_effective_fraction: float = MIN_EFFECTIVE_SOLDER_AREA_FRACTION,
) -> float:
    """Compute single-lead thermal resistance R_lead = L/(k*w*t) + R_solder_fillet (C/W)."""
    def_l, def_w, def_t = _LEAD_STYLE_DEFAULTS_MM.get(
        lead_style, _LEAD_STYLE_DEFAULTS_MM["gull_wing"]
    )
    l_mm = float(lead_length_mm) if lead_length_mm is not None else def_l
    w_mm = float(lead_width_mm) if lead_width_mm is not None else def_w
    t_mm = float(lead_thickness_mm) if lead_thickness_mm is not None else def_t
    if leadframe_k_w_per_mk is not None:
        k_lf = float(leadframe_k_w_per_mk)
    elif leadframe_alloy == "alloy42":
        k_lf = LEADFRAME_K_ALLOY42_W_PER_MK
    else:
        k_lf = LEADFRAME_K_COPPER_W_PER_MK
    if not all(math.isfinite(x) and x > 0.0 for x in (l_mm, w_mm, t_mm, k_lf)):
        raise ValueError("Lead dimensions and leadframe conductivity must be positive finite.")
    r_leadframe = (l_mm * 1.0e-3) / (k_lf * (w_mm * 1.0e-3) * (t_mm * 1.0e-3))
    if solder_fillet_rth_c_per_w is not None:
        r_fillet = float(solder_fillet_rth_c_per_w)
        if not math.isfinite(r_fillet) or r_fillet < 0.0:
            raise ValueError("solder_fillet_rth_c_per_w must be non-negative finite.")
    else:
        a_pad = (
            float(pad_area_mm2)
            if (pad_area_mm2 is not None and float(pad_area_mm2) > 0.0)
            else max(w_mm * max(0.5 * l_mm, 0.4), 0.08)
        )
        r_fillet = compute_solder_resistance_c_per_w(
            a_pad,
            standoff_mm=solder_standoff_mm,
            solder_k_w_per_mk=solder_k_w_per_mk,
            stencil_coverage=1.0,
            void_fraction=void_fraction,
            via_wick_fraction=0.0,
            min_effective_fraction=min_effective_fraction,
        )
    return r_leadframe + r_fillet


def compute_bga_ball_resistance_c_per_w(
    *,
    ball_height_mm: float = 0.25,
    pad_radius_mm: float = 0.15,
    mid_radius_mm: float | None = None,
    solder_k_w_per_mk: float = SOLDER_K_SAC305_W_PER_MK,
    void_fraction: float = 0.0,
    min_effective_fraction: float = MIN_EFFECTIVE_SOLDER_AREA_FRACTION,
) -> float:
    """Compute single BGA solder ball resistance R_ball = h_ball / (k_solder * pi * r_pad * r_mid)."""
    h_mm = float(ball_height_mm)
    r_pad = float(pad_radius_mm)
    r_mid = float(mid_radius_mm) if mid_radius_mm is not None else 1.2 * r_pad
    k_s = float(solder_k_w_per_mk)
    if not all(math.isfinite(x) and x > 0.0 for x in (h_mm, r_pad, r_mid, k_s)):
        raise ValueError("BGA ball dimensions and solder conductivity must be positive finite.")
    f_v = min(max(float(void_fraction), 0.0), 1.0)
    floor = max(float(min_effective_fraction), 1.0e-6)
    eff_frac = max(1.0 - f_v, floor)
    return (h_mm * 1.0e-3) / (k_s * math.pi * (r_pad * 1.0e-3) * (r_mid * 1.0e-3) * eff_frac)


@dataclass(frozen=True, slots=True)
class InterconnectConfig:
    """Configurable solder, leadframe, and BGA ball parameters for multi-node interconnect modeling."""

    solder_k_w_per_mk: float = SOLDER_K_SAC305_W_PER_MK
    solder_standoff_mm: float = 0.075
    stencil_coverage: float = 0.75
    void_fraction: float = 0.0
    via_wick_fraction: float = 0.0
    min_effective_solder_fraction: float = MIN_EFFECTIVE_SOLDER_AREA_FRACTION
    leadframe_alloy: Literal["copper", "alloy42"] = "copper"
    leadframe_k_w_per_mk: float | None = None
    lead_style: Literal["auto", "gull_wing", "j_lead", "qfn"] = "auto"
    lead_length_mm: float | None = None
    lead_width_mm: float | None = None
    lead_thickness_mm: float | None = None
    solder_fillet_rth_c_per_w: float | None = None
    bga_ball_height_mm: float = 0.25
    bga_pad_radius_mm: float | None = None
    bga_mid_radius_mm: float | None = None
    bga_die_shadow_ratio: float = 0.5
    bga_substrate_r_spread_c_per_w: float | None = None
    # Optional explicit branch overrides for analytical validation or custom packages.
    r_epad_branch_c_per_w: float | None = None
    r_lead_per_pin_c_per_w: float | None = None
    r_j_to_leads_internal_c_per_w: float | None = None


_INTERCONNECT_CONFIG_FIELDS: frozenset[str] = frozenset(
    {
        "solder_k_w_per_mk",
        "solder_standoff_mm",
        "stencil_coverage",
        "void_fraction",
        "via_wick_fraction",
        "min_effective_solder_fraction",
        "leadframe_alloy",
        "leadframe_k_w_per_mk",
        "lead_style",
        "lead_length_mm",
        "lead_width_mm",
        "lead_thickness_mm",
        "solder_fillet_rth_c_per_w",
        "bga_ball_height_mm",
        "bga_pad_radius_mm",
        "bga_mid_radius_mm",
        "bga_die_shadow_ratio",
        "bga_substrate_r_spread_c_per_w",
        "r_epad_branch_c_per_w",
        "r_lead_per_pin_c_per_w",
        "r_j_to_leads_internal_c_per_w",
    }
)


def merge_interconnect_config(
    base: InterconnectConfig | None,
    override: InterconnectConfig | Mapping[str, Any] | None,
) -> InterconnectConfig | None:
    """Merge user interconnect overrides onto an auto-extracted base `InterconnectConfig`."""
    if override is None:
        return base
    if isinstance(override, InterconnectConfig):
        if base is None:
            return override
        updates = {
            k: getattr(override, k)
            for k in _INTERCONNECT_CONFIG_FIELDS
            if getattr(override, k) != getattr(InterconnectConfig(), k)
        }
        return replace(base, **updates) if updates else base
    if isinstance(override, Mapping):
        unknown = set(override.keys()) - _INTERCONNECT_CONFIG_FIELDS
        if unknown:
            raise ValueError(f"Unknown InterconnectConfig field(s): {sorted(unknown)}")
        updates = {k: v for k, v in override.items() if v is not None}
        if not updates:
            return base
        return replace(base or InterconnectConfig(), **updates)
    raise TypeError(f"Unsupported interconnect override type: {type(override).__name__}")


def estimate_epad_via_wick_interconnect(
    board: BoardGeometry,
    pad_groups: PadContactGroups | None,
) -> InterconnectConfig | None:
    """Estimate uncapped via-in-pad wicking loss when thermal vias pierce an EPAD."""
    if (
        pad_groups is None
        or pad_groups.package_kind != "epad_leads"
        or pad_groups.epad_wkb_hex is None
        or pad_groups.epad_area_mm2 <= 0.0
        or not getattr(board, "vias", None)
    ):
        return None
    epad_geom = shapely.from_wkb(pad_groups.epad_wkb_hex)
    uncapped_bores = []
    for v in board.vias:
        if float(getattr(v, "drill_mm", 0.0) or 0.0) <= 0.0:
            continue
        if float(getattr(v, "fill_k_w_per_mk", 0.0) or 0.0) > 0.0:
            continue
        pt = shapely.Point(float(v.x_mm), float(v.y_mm))
        if epad_geom.covers(pt):
            uncapped_bores.append(pt.buffer(0.5 * float(v.drill_mm), quad_segs=24))
    if not uncapped_bores:
        return None
    drill_frac = (
        epad_geom.intersection(shapely.union_all(uncapped_bores)).area
        / pad_groups.epad_area_mm2
    )
    wick_frac = compute_epad_via_wick_fraction(drill_frac)
    return InterconnectConfig(via_wick_fraction=wick_frac) if wick_frac > 0.0 else None


@dataclass(frozen=True, slots=True)
class PadContactGroups:
    """Typed mounting-face solder pad groups separating EPAD, peripheral leads, and BGA balls."""

    package_kind: Literal["epad_leads", "leaded", "bga", "generic"] = "generic"
    epad_wkb_hex: str | None = None
    epad_area_mm2: float = 0.0
    lead_wkb_hex: str | None = None
    lead_count: int = 0
    lead_area_mm2: float = 0.0
    lead_pad_wkbs: tuple[str, ...] = ()
    bga_inner_wkb_hex: str | None = None
    bga_outer_wkb_hex: str | None = None
    bga_inner_count: int = 0
    bga_outer_count: int = 0
    bga_mean_pad_radius_mm: float = 0.0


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
    # JSON-safe geometry in board coordinates (mm), separate from the display/body box.
    contact_wkb_hex: str | None = None
    # Trial contacts may already be clipped exactly to board edges/cutouts.
    contact_clipped_to_board: bool = False
    uniform_component_area: bool = False
    case_emissivity: float | None = None
    heatsink_fin_density_per_cm: float | None = None
    heatsink_conductivity_w_per_mk: float | None = None
    heatsink_fin_height_mm: float | None = None
    heatsink_base_thickness_mm: float | None = None
    heatsink_fin_thickness_mm: float | None = None
    heatsink_footprint_mm: tuple[float, float] | None = None
    heatsink_h_conv_w_per_m2k: float | None = None
    heatsink_rho_cp_j_per_m3k: float | None = None
    package_capacitance_j_per_k: float | None = None
    theta_jc_bottom_c_per_w: float | None = None
    psi_jt_c_per_w: float | None = None
    psi_jb_c_per_w: float | None = None
    pad_groups: PadContactGroups | None = None
    interconnect: InterconnectConfig | None = None
    package_family: str | None = None


@dataclass(frozen=True, slots=True)
class DeviceThermalResult:
    """Per-device junction and board thermal summary (JEDEC 2R, multi-node, or surface model)."""

    refdes: str
    layer: str
    power_w: float
    board_temp_c: float
    junction_temp_c: float | None
    tj_max_c: float | None
    margin_c: float | None
    over_temp: bool
    heat_to_board_w: float
    heat_to_top_w: float
    heat_to_board_ratio: float
    model_kind: Literal["2r", "surface", "3d_voxel"]
    case_top_temp_c: float | None = None
    heat_to_epad_w: float | None = None
    heat_to_leads_w: float | None = None
    heat_to_balls_inner_w: float | None = None
    heat_to_balls_outer_w: float | None = None
    psi_jt_implied_c_per_w: float | None = None
    psi_jb_implied_c_per_w: float | None = None
    psi_jt_spec_c_per_w: float | None = None
    psi_jb_spec_c_per_w: float | None = None
    energy_balance_rel_err: float | None = None
    network_topology: Literal["legacy_2r", "epad_leads", "bga", "leaded", "surface"] = "legacy_2r"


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
    chassis_heat_w: float = 0.0
    top_package_heat_w: float = 0.0
    storage_heat_w: float = 0.0
    heat_balance_error_w: float = 0.0
    boundary_converged: bool = False
    mean_h_conv_top_w_per_m2k: float = 0.0
    mean_h_conv_bottom_w_per_m2k: float = 0.0
    face_convection_heat_w: float = 0.0
    face_radiation_heat_w: float = 0.0
    # The primary node drives electrical feedback. On split foil the
    # hottest fragment in each cell is tracked separately for the heatmap.
    peak_map_c: np.ndarray | None = None
    joule_power_map_w: np.ndarray | None = None
    ground_joule_power_w: float = 0.0
    return_net: str | None = None
    return_notes: tuple[str, ...] = ()
    solid_results: dict[str, Solid3DThermalResult] = field(default_factory=dict)
    solid_convection_heat_w: float = 0.0
    solid_radiation_heat_w: float = 0.0
    solid_fixed_bc_heat_w: float = 0.0
    solid_3d_warnings: tuple[str, ...] = ()

    @property
    def solid_3d_results(self) -> list[Solid3DThermalResult]:
        """Backward-compatible list view of device-scoped 3D voxel results."""
        return [res for res in self.solid_results.values() if res.refdes]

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
    ground_joule_power_w: float = 0.0


@dataclass(slots=True)
class TransientThermal25DResult:
    """Transient / pulsed 2.5D PCB thermal time-domain trajectory and final state."""

    times_s: np.ndarray
    peak_temp_c: np.ndarray
    peak_temp_rise_c: np.ndarray
    mean_temp_c: np.ndarray
    total_power_w: np.ndarray
    device_junction_temps_c: dict[str, np.ndarray]
    total_heat_capacity_j_per_k: float
    final_result: Thermal25DResult
    snapshots: list[Thermal25DResult] = field(default_factory=list)
    device_board_temps_c: dict[str, np.ndarray] = field(default_factory=dict)
    solid_peak_temps_c: dict[str, np.ndarray] = field(default_factory=dict)
    storage_heat_w: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    heat_balance_error_w: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    boundary_converged: np.ndarray = field(default_factory=lambda: np.ones(0, dtype=bool))
    device_powers_w: dict[str, np.ndarray] = field(default_factory=dict)
    snapshot_times_s: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    preconditioner_builds: int = 0
    device_peak_junction_temp_c: dict[str, float] = field(default_factory=dict)
    device_peak_board_temp_c: dict[str, float] = field(default_factory=dict)
    device_worst_margin_c: dict[str, float | None] = field(default_factory=dict)
    device_t_reach_tj_max_s: dict[str, float | None] = field(default_factory=dict)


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
    extra_rail_ir_results: dict[str, DcIr25DResult] = field(default_factory=dict)
    return_net: str | None = None

    @property
    def ground_ir_result(self) -> DcIr25DResult | None:
        return self.extra_rail_ir_results.get(self.return_net) if self.return_net else None

    @property
    def ground_joule_power_w(self) -> float:
        return self.thermal_result.ground_joule_power_w


def linearized_radiation_h(
    surface_temp_c: np.ndarray | float,
    ambient_temp_c: float,
    emissivity: float,
) -> np.ndarray:
    """Exact secant linearized radiation coefficient h_rad (W/(m^2*K)) in Kelvin.

    Satisfies `h_rad * (T_s - T_amb) == emissivity * sigma * (T_s_K^4 - T_amb_K^4)`
    and reduces identically to `4 * emissivity * sigma * T_amb_K^3` as `T_s -> T_amb`.
    """
    t_a_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN
    if not math.isfinite(t_a_k) or t_a_k <= 0.0:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    t_s_k = np.asarray(surface_temp_c, dtype=np.float64) + CELSIUS_TO_KELVIN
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

    if not math.isfinite(ambient_temp_c) or float(ambient_temp_c) <= -CELSIUS_TO_KELVIN:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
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


def plate_rayleigh(rise_c: float, length_m: float, ambient_c: float) -> float:
    """Diagnostic Rayleigh number at the mean film temperature of a plate."""
    film_k = ambient_c + CELSIUS_TO_KELVIN + 0.5 * rise_c
    nu = _AIR_NU_300K * (film_k / 300.0) ** _AIR_NU_EXP
    return GRAVITY_M_PER_S2 * abs(rise_c) * length_m**3 * _AIR_PR / (film_k * nu**2)


def pcb_natural_convection_h(
    temp_rise_c: np.ndarray | float,
    char_length_m: float,
    orientation: ConvectionOrientation | str = "horizontal_up",
    *,
    ambient_temp_c: float = 25.0,
    half_short_side_m: float | None = None,
) -> np.ndarray:
    """Mean free-air h (W/m²/K) for unobstructed isothermal plates.

    A. Jaffer (2023), https://www.mdpi.com/2673-7264/3/1/148, horizontal
    formulas in the summary and Churchill-Chu Eq. (2) for vertical plates.
    Reported Ra ranges are 1–1e12 upward and vertical, 1e6–1e12 downward.
    Smaller plates can require extrapolation, especially on the underside.
    Applying these averages cell by cell to a nonisothermal PCB is approximate.

    Supply height for vertical plates and area/perimeter for horizontal ones.
    For the stable face supply half the rectangle's short side (Jaffer §16).
    When only A/P is available, assume a square with half-side 2A/P.
    """
    if char_length_m <= 0.0 or not math.isfinite(char_length_m):
        raise ValueError("char_length_m must be a positive finite length in meters.")
    if orientation not in _CONVECTION_ORIENTATIONS:
        raise ValueError(f"Unsupported convection orientation {orientation!r}.")
    rise = np.asarray(temp_rise_c, dtype=np.float64)
    film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * rise
    if not np.all(np.isfinite(film_k) & (film_k > 0.0)):
        raise ValueError("Film temperature must be positive and finite in kelvin.")
    nu = _AIR_NU_300K * (film_k / 300.0) ** _AIR_NU_EXP
    k_air = _AIR_K_300K * (film_k / 300.0) ** _AIR_K_EXP
    ra = GRAVITY_M_PER_S2 * np.abs(rise) * char_length_m**3 * _AIR_PR / (film_k * nu**2)
    if orientation == "vertical":
        psi = (1.0 + (0.492 / _AIR_PR) ** (9.0 / 16.0)) ** (8.0 / 27.0)
        nusselt = (0.825 + 0.387 * ra ** (1.0 / 6.0) / psi) ** 2
    else:
        nu0_up = 2.0 / math.pi
        nu_up = nu0_up * (
            math.sqrt(1.0 - 1.0 / math.sqrt(8.0)) + 0.5 * (nu0_up * ra) ** (1.0 / 6.0)
        ) ** 2
        nu0_vertical = 8.0**1.25 / math.pi**2
        p = math.sqrt(1.0 / 3.0)
        xi = (1.0 + (0.5 / _AIR_PR) ** p) ** (1.0 / p)
        if half_short_side_m is None:
            half_short_side_m = 2.0 * char_length_m
        if not math.isfinite(half_short_side_m) or half_short_side_m <= 0.0:
            raise ValueError("half_short_side_m must be positive and finite.")
        ratio = half_short_side_m / char_length_m
        ra_down = ra * ratio**3
        nu_down = nu0_vertical / 4.0 + nu0_vertical**1.2 / 2.0**1.4 * (ra_down / xi) ** 0.2
        unstable = rise >= 0.0 if orientation == "horizontal_up" else rise < 0.0
        nusselt = np.where(unstable, nu_up, nu_down / ratio)
    return np.asarray(nusselt * k_air / char_length_m, dtype=np.float64)


def _blend_mixed_convection_h(
    h_forced: float | np.ndarray,
    h_natural: float | np.ndarray,
) -> float | np.ndarray:
    """Churchill-Usagi cubic blend for assisting/transverse mixed convection."""
    blended = (
        np.asarray(h_forced, dtype=np.float64) ** 3 + np.asarray(h_natural, dtype=np.float64) ** 3
    ) ** (1.0 / 3.0)
    if np.ndim(h_forced) == 0 and np.ndim(h_natural) == 0:
        return float(blended)
    return np.asarray(blended, dtype=np.float64)


def heat_balance_ok(th_res: Thermal25DResult) -> bool:
    """Check whether thermal global heat balance error is within tolerance."""
    err = float(th_res.heat_balance_error_w)
    if not math.isfinite(err):
        return False
    tol_w = max(1.0e-7, 1.0e-4 * abs(float(th_res.total_power_w)))
    return abs(err) <= tol_w


def pcb_forced_convection_h(
    airflow_m_per_s: float,
    char_length_m: float,
    *,
    ambient_temp_c: float = 25.0,
    temp_rise_c: float | np.ndarray = 0.0,
) -> float | np.ndarray:
    """Mean forced-only h (W/m²/K) over a smooth isothermal flat plate.

    Çengel, Introduction to Thermodynamics and Heat Transfer, 2nd ed.,
    p. 567, external parallel flow. L is the actual streamwise distance.
    Laminar Pr >= 0.6, transition at Re_L = 5e5, combined laminar/turbulent
    correlation through Re_L = 1e7 for 0.6 <= Pr <= 60. Air properties are
    evaluated at film temperature T_f = ambient_temp_c + 0.5 * temp_rise_c.
    Assumes forced flow dominates buoyancy (Gr/Re² << 1), no impinging jets.
    """
    u = float(airflow_m_per_s)
    if not math.isfinite(u) or u < 0.0:
        raise ValueError("airflow_m_per_s must be finite and nonnegative.")
    flow_len_m = float(char_length_m)
    if not math.isfinite(flow_len_m) or flow_len_m <= 0.0:
        raise ValueError("char_length_m must be a positive finite streamwise length.")
    is_scalar = np.ndim(temp_rise_c) == 0
    rise = np.asarray(temp_rise_c, dtype=np.float64)
    film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * rise
    if not np.all(np.isfinite(film_k) & (film_k > 0.0)):
        raise ValueError("Film temperature must be positive and finite in kelvin.")
    t_ratio = film_k / 300.0
    nu = _AIR_NU_300K * t_ratio**_AIR_NU_EXP
    k_air = _AIR_K_300K * t_ratio**_AIR_K_EXP
    re_l = u * flow_len_m / nu
    if np.any(re_l > 1.0e7):
        raise ValueError("Flat-plate forced convection requires Re_L <= 1e7.")
    pr_13 = _AIR_PR ** (1.0 / 3.0)
    nu_lam = 0.664 * np.sqrt(re_l) * pr_13
    nu_turb = (0.037 * (re_l**0.8) - 871.0) * pr_13
    nu_forced = np.where(re_l <= 5.0e5, nu_lam, nu_turb)
    h_forced = nu_forced * k_air / flow_len_m
    if is_scalar:
        return float(h_forced)
    return np.asarray(h_forced, dtype=np.float64)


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


def _via_wall_samples(via: ThermalViaSpec, xe: np.ndarray, ye: np.ndarray):
    """Split the outside of the plated barrel at grid lines, in board millimetres.

    The specified drill diameter is the plating OD. A smooth circle uses exact
    arcs. A routed slot uses the actual straight/faceted drill outline. Return
    one contact point per interval plus its length, without a board-sized mask.
    """
    x, y, radius = via.x_mm, via.y_mm, via.drill_mm / 2

    def crossings(edges, lo, hi):
        return edges[edges.searchsorted(lo, "right") : edges.searchsorted(hi)]

    outline = np.asarray(via.drill_outline_mm, dtype=float)
    if len(outline) >= 3 and not np.allclose(
        np.linalg.norm(outline - (x, y), axis=1), radius, atol=1e-10, rtol=1e-9
    ):
        poly = Polygon(outline)
        ring = poly.exterior
        # Orient counter-clockwise so the right normal points into the land.
        vertices = np.asarray(ring.coords)
        if not ring.is_ccw:
            vertices = vertices[::-1]
        samples, lengths = [], []
        for p, q in zip(vertices[:-1], vertices[1:], strict=True):
            d = q - p
            length = math.hypot(*d)
            if length == 0:
                continue
            cuts = [0.0, 1.0]
            for axis, edges in enumerate((xe, ye)):
                if d[axis] != 0:
                    lo, hi = sorted((p[axis], q[axis]))
                    cuts.extend((crossings(edges, lo, hi) - p[axis]) / d[axis])
            t = np.unique(cuts)
            mid = p + (0.5 * (t[1:] + t[:-1]))[:, None] * d
            # When the wall lies on a grid line, choose the cell outside the hole.
            samples.append(np.nextafter(mid, mid + (d[1], -d[0])))
            lengths.append(length * np.diff(t))
        if not samples:
            raise ValueError("Empty thermal drill outline.")
        points = np.concatenate(samples)
        weight = np.concatenate(lengths)
    else:
        a = np.arccos(np.clip((crossings(xe, x - radius, x + radius) - x) / radius, -1, 1))
        b = np.arcsin(np.clip((crossings(ye, y - radius, y + radius) - y) / radius, -1, 1))
        # Split at extrema too, so tangency to a grid line cannot move a whole arc.
        quadrants = np.linspace(0, math.tau, 5)
        t = np.unique(np.r_[quadrants, a, math.tau - a, b % math.tau, math.pi - b])
        mid = (t[1:] + t[:-1]) * 0.5
        points = (x, y) + radius * np.column_stack((np.cos(mid), np.sin(mid)))
        weight = radius * np.diff(t)

    col = np.searchsorted(xe, points[:, 0], side="right") - 1
    row = np.searchsorted(ye, points[:, 1], side="right") - 1
    inside = (col >= 0) & (col < len(xe) - 1) & (row >= 0) & (row < len(ye) - 1)
    return row[inside], col[inside], points[inside], weight[inside]


def _via_contact_nodes(node_ids, graph, start, row, col, points):
    """Pick the copper touching each arc, including a secondary land in a split cell."""
    nodes = node_ids[row, col]
    if graph is None or not graph.secondary_cells.size:
        return nodes
    cells = row * node_ids.shape[1] + col
    lo = np.searchsorted(graph.secondary_cells, cells)
    hi = np.searchsorted(graph.secondary_cells, cells, side="right")
    split = np.flatnonzero(hi > lo)
    if not split.size:
        return nodes
    # Only compare an arc to fragments in its own cut cell. Vectorizing the
    # nearest-piece search keeps a board with thousands of plated holes from
    # doing an independent GEOS call per arc and copper layer.
    count = hi[split] - lo[split]
    idx = np.repeat(np.arange(len(split)), count)
    offset = np.cumsum(count) - count
    parts = lo[split][idx] + np.arange(len(idx)) - offset[idx]
    probes = shapely.points(points[split])
    distances = shapely.distance(graph.secondary_parts[parts], probes[idx])
    primary = shapely.distance(graph.primary_parts[lo[split]], probes)
    shortest = np.minimum.reduceat(distances, offset)
    # Stable ties retain the primary, then the first secondary fragment.
    contenders = np.where(distances == shortest[idx], parts, len(graph.secondary_cells))
    nearest = np.minimum.reduceat(contenders, offset)
    hit = shortest < primary
    nodes[split[hit]] = start + nearest[hit]
    return nodes


def _contact_intersection_areas(parts, contact):
    """Area of each split fragment in contact with a possibly large pad array."""
    if contact.geom_type != "MultiPolygon" or len(contact.geoms) < 16:
        return shapely.area(shapely.intersection(parts, contact))
    # A MultiPolygon has disjoint interiors. Intersect each candidate pair
    # independently instead of overlaying the entire BGA for every fragment.
    lands = shapely.get_parts(contact)
    owner, land = shapely.STRtree(lands).query(parts)
    areas = shapely.area(shapely.intersection(parts[owner], lands[land]))
    return np.bincount(owner, weights=areas, minlength=len(parts))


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
        strict_sorted = strict_ids[np.argsort(t_key[strict_ids], kind="stable")] if len(strict_ids) else strict_ids
        need_ties = max(0, k_cand - len(strict_sorted))
        tie_ids = np.flatnonzero(t_key == cutoff)[: max(need_ties, top_n * max_suppressed)]
        hotspots = _scan_order(np.concatenate([strict_sorted, tie_ids]))
        if len(hotspots) >= top_n:
            return hotspots

    flat_order = np.lexsort((np.arange(t_flat.size), t_key))
    return _scan_order(flat_order)


@dataclass(frozen=True, slots=True)
class _BoardBranchCoupling:
    """One interconnect branch connecting an internal package node to PCB grid/foil nodes."""

    branch_kind: Literal["epad", "leads", "bga_inner", "bga_outer"]
    src_node_idx: int
    cell_ids: np.ndarray
    contact_nodes: np.ndarray
    cell_weights: np.ndarray
    g_cells: np.ndarray


@dataclass(frozen=True, slots=True)
class _JunctionNodeSpec:
    """Internal precomputed 2R or compact multi-node package coupling to the 2.5D board grid."""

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
    contact_nodes: np.ndarray | None = None
    case_emissivity: float | None = None
    package_capacitance_j_per_k: float | None = None
    solid_attached: bool = False
    network_topology: Literal["legacy_2r", "epad_leads", "bga", "leaded"] = "legacy_2r"
    top_node_idx: int | None = None
    internal_node_indices: tuple[int, ...] = ()
    internal_edges: tuple[tuple[int, int, float], ...] = ()
    board_branches: tuple[_BoardBranchCoupling, ...] = ()
    psi_jt_spec_c_per_w: float | None = None
    psi_jb_spec_c_per_w: float | None = None
    package_family: str | None = None


_PACKAGE_JUNCTION_CAPACITANCE_PRIORS_J_PER_K: tuple[tuple[str, float], ...] = (
    ("TO-247", 1.20),
    ("TO-220", 0.60),
    ("D2PAK", 0.45),
    ("TO-263", 0.45),
    ("DPAK", 0.25),
    ("TO-252", 0.25),
    ("SOT-223", 0.15),
    ("SOT-89", 0.08),
    ("POWERFLAT", 0.08),
    ("LFPAK", 0.12),
    ("DFN", 0.03),
    ("QFN", 0.05),
    ("BGA", 0.12),
    ("LQFP", 0.09),
    ("TQFP", 0.08),
    ("QFP", 0.09),
    ("SOIC", 0.06),
    ("SOP", 0.06),
    ("TSSOP", 0.04),
    ("MSOP", 0.025),
    ("SOT-23", 0.015),
    ("SC-70", 0.008),
    ("WLCSP", 0.008),
)


def estimate_junction_capacitance_j_per_k(
    package_family: str | None,
    body_area_m2: float,
) -> float:
    """Estimate lumped junction/package thermal capacitance (J/K) from family and footprint area.

    Uses physically grounded package-family priors blended with footprint area scaling
    (molded epoxy + silicon die + copper leadframe effective areal heat capacity ~630 J/(m^2*K)).
    """
    area_m2 = max(float(body_area_m2) if math.isfinite(body_area_m2) else 0.0, 1.0e-6)
    # Effective areal heat capacity for ~1 mm molded package with die + leadframe.
    area_est = 630.0 * area_m2
    fam_norm = (package_family or "").strip().upper().replace("_", "-")
    family_prior: float | None = None
    if fam_norm:
        for prefix, cap_val in _PACKAGE_JUNCTION_CAPACITANCE_PRIORS_J_PER_K:
            if prefix in fam_norm:
                family_prior = cap_val
                break
    if family_prior is not None:
        # Blend family baseline with footprint area so large QFN/BGA scale upward naturally.
        est = max(0.5 * family_prior, min(4.0 * family_prior, 0.5 * family_prior + 0.5 * area_est))
    else:
        est = area_est
    return float(min(5.0, max(0.005, est)))


def evaluate_power_waveform(
    waveform: Mapping[str, Any] | None,
    t_s: float,
) -> float:
    """Evaluate a non-negative dimensionless power scale factor at time ``t_s`` (seconds).

    Piecewise-constant waveforms follow Backward-Euler interval semantics on ``(t_{k-1}, t_k]``:
    a pulse spanning ``[t_start, t_end]`` is ON for ``t_start < t <= t_end`` (and at ``t == 0``
    if ``t_start == 0``), while a step at ``t_on > 0`` turns ON for ``t > t_on``.
    """
    if waveform is None:
        return 1.0
    wf_type = str(waveform.get("type", "constant")).strip().lower()
    t = float(t_s)
    if not math.isfinite(t) or t < 0.0:
        raise ValueError(f"Waveform evaluation time must be non-negative finite, got {t_s!r}.")

    def _nonneg(val: Any, default: float) -> float:
        out = default if val is None else float(val)
        if not math.isfinite(out) or out < 0.0:
            raise ValueError(f"Waveform scale must be non-negative finite, got {val!r}.")
        return out

    if wf_type == "constant":
        return _nonneg(waveform.get("scale"), 1.0)

    if wf_type == "step":
        t_on = _nonneg(waveform.get("t_on_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t_on == 0.0:
            return on_s
        return on_s if t > t_on + 1.0e-15 else off_s

    if wf_type == "pulse":
        t_start = _nonneg(waveform.get("t_start_s"), 0.0)
        if waveform.get("t_end_s") is not None:
            t_end = _nonneg(waveform.get("t_end_s"), t_start)
        elif waveform.get("pulse_width_s") is not None:
            t_end = t_start + _nonneg(waveform.get("pulse_width_s"), 0.0)
        else:
            t_end = t_start
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t_end <= t_start:
            return off_s
        if t == 0.0:
            return on_s if t_start == 0.0 else off_s
        return on_s if (t > t_start + 1.0e-15 and t <= t_end + 1.0e-15) else off_s

    if wf_type == "duty_cycle":
        period = float(waveform.get("period_s") or 0.0)
        if not math.isfinite(period) or period <= 0.0:
            raise ValueError("duty_cycle waveform requires positive period_s.")
        duty = float(waveform.get("duty") if waveform.get("duty") is not None else 0.5)
        if not math.isfinite(duty) or duty < 0.0 or duty > 1.0:
            raise ValueError("duty_cycle waveform requires duty in [0, 1].")
        phase = _nonneg(waveform.get("phase_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if duty <= 0.0:
            return off_s
        if duty >= 1.0:
            return on_s
        on_dur = duty * period
        if t == 0.0:
            tau0 = (-phase) % period
            return on_s if tau0 < on_dur - 1.0e-15 else off_s
        rel = t - phase
        tau = rel % period
        if tau <= 1.0e-15:
            tau = period
        return on_s if tau <= on_dur + 1.0e-15 else off_s

    if wf_type == "cooldown":
        t_off = _nonneg(waveform.get("t_off_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t == 0.0:
            return on_s if t_off >= 0.0 else off_s
        return off_s if t > t_off + 1.0e-15 else on_s

    if wf_type == "piecewise_linear":
        pts = waveform.get("points")
        if not isinstance(pts, Sequence) or len(pts) < 2:
            raise ValueError("piecewise_linear waveform requires at least 2 [time_s, scale] points.")
        ts = np.array([float(p[0]) for p in pts], dtype=np.float64)
        ys = np.array([float(p[1]) for p in pts], dtype=np.float64)
        if not (np.all(np.isfinite(ts)) and np.all(np.isfinite(ys))):
            raise ValueError("piecewise_linear points must be finite.")
        if np.any(ts < 0.0) or np.any(ys < 0.0) or np.any(np.diff(ts) <= 0.0):
            raise ValueError(
                "piecewise_linear points must have strictly increasing non-negative times "
                "and non-negative scales."
            )
        return float(np.interp(t, ts, ys))

    raise ValueError(f"Unknown waveform type: {wf_type!r}.")


def extract_waveform_breakpoints(
    waveform: Mapping[str, Any] | None,
    duration_s: float,
    *,
    max_breakpoints: int = 64,
) -> list[float]:
    """Return transition times strictly inside ``(0, duration_s)`` for a waveform."""
    if waveform is None or duration_s <= 0.0:
        return []
    wf_type = str(waveform.get("type", "constant")).strip().lower()
    pts: list[float] = []
    if wf_type == "step":
        t_on = float(waveform.get("t_on_s") or 0.0)
        if 0.0 < t_on < duration_s:
            pts.append(t_on)
    elif wf_type == "pulse":
        t_start = float(waveform.get("t_start_s") or 0.0)
        if waveform.get("t_end_s") is not None:
            t_end = float(waveform["t_end_s"])
        elif waveform.get("pulse_width_s") is not None:
            t_end = t_start + float(waveform["pulse_width_s"])
        else:
            t_end = t_start
        for val in (t_start, t_end):
            if 0.0 < val < duration_s:
                pts.append(val)
    elif wf_type == "cooldown":
        t_off = float(waveform.get("t_off_s") or 0.0)
        if 0.0 < t_off < duration_s:
            pts.append(t_off)
    elif wf_type == "duty_cycle":
        period = float(waveform.get("period_s") or 0.0)
        duty = float(waveform.get("duty") if waveform.get("duty") is not None else 0.5)
        phase = float(waveform.get("phase_s") or 0.0)
        if period > 0.0 and 0.0 < duty < 1.0:
            k_start = max(0, int(math.floor(-phase / period)))
            for k in range(k_start, k_start + max_breakpoints):
                t_rise = phase + k * period
                t_fall = t_rise + duty * period
                if t_rise >= duration_s:
                    break
                if 0.0 < t_rise < duration_s:
                    pts.append(t_rise)
                if 0.0 < t_fall < duration_s:
                    pts.append(t_fall)
                if len(pts) >= max_breakpoints:
                    break
    elif wf_type == "piecewise_linear":
        raw_pts = waveform.get("points") or ()
        for p in raw_pts:
            t_val = float(p[0])
            if 0.0 < t_val < duration_s:
                pts.append(t_val)
    return pts[:max_breakpoints]


def build_piecewise_uniform_time_grid(
    duration_s: float,
    *,
    dt_s: float | None = None,
    n_steps: int | None = None,
    time_grid_mode: str = "piecewise_uniform",
    breakpoints_s: Sequence[float] = (),
    steps_per_decade: int = 10,
    max_steps: int = 500,
) -> np.ndarray:
    """Build a strictly increasing time grid on ``[0, duration_s]``.

    In ``piecewise_uniform`` mode, multi-decade durations are partitioned into segments
    (at decade boundaries and exact waveform transition breakpoints), each subdivided with a
    uniform ``dt`` so Backward-Euler LU/AMG preconditioners are reused across every step in a
    segment.
    """
    dur = float(duration_s)
    if not math.isfinite(dur) or dur <= 0.0:
        raise ValueError("duration_s must be positive and finite.")
    cap_steps = max(1, int(max_steps))
    tol = 1.0e-12 * max(1.0, dur)

    clean_bps = sorted(
        {
            float(b)
            for b in breakpoints_s
            if math.isfinite(float(b)) and tol < float(b) < dur - tol
        }
    )

    if dt_s is not None:
        dt = float(dt_s)
        if not math.isfinite(dt) or dt <= 0.0:
            raise ValueError("dt_s must be positive and finite.")
        steps = max(1, int(math.ceil(dur / dt - 1.0e-12)))
        if steps > cap_steps:
            steps = cap_steps
            grid = np.linspace(0.0, dur, steps + 1, dtype=np.float64)
        else:
            grid_t = np.arange(1, steps, dtype=np.float64) * dt
            grid = np.r_[0.0, grid_t[grid_t < dur - tol], dur]
        if clean_bps:
            merged = np.sort(np.r_[grid, np.asarray(clean_bps, dtype=np.float64)])
            keep = [float(merged[0])]
            for v in merged[1:]:
                if float(v) - keep[-1] > tol:
                    keep.append(float(v))
            if dur - keep[-1] > tol:
                keep.append(dur)
            else:
                keep[-1] = dur
            grid = np.asarray(keep, dtype=np.float64)
        return grid

    if time_grid_mode == "uniform":
        steps = 20 if n_steps is None else int(n_steps)
        if steps < 1:
            raise ValueError("n_steps must be at least 1.")
        steps = min(steps, cap_steps)
        if not clean_bps:
            return np.linspace(0.0, dur, steps + 1, dtype=np.float64)
        # Partition [0, dur] at breakpoints, allocating steps proportionally while keeping
        # uniform dt inside every segment.
        edges = [0.0, *clean_bps, dur]
        n_segs = len(edges) - 1
        eff_steps = max(steps, n_segs)
        seg_steps = [1] * n_segs
        rem = max(0, min(eff_steps, cap_steps) - n_segs)
        if rem > 0:
            lengths = [edges[i + 1] - edges[i] for i in range(n_segs)]
            alloc = [int(math.floor(rem * (L / dur))) for L in lengths]
            for i in range(n_segs):
                seg_steps[i] += alloc[i]
            leftover = rem - sum(alloc)
            order = sorted(range(n_segs), key=lambda i: lengths[i], reverse=True)
            for idx in range(leftover):
                seg_steps[order[idx % n_segs]] += 1
        pts_out = [0.0]
        for i, cnt in enumerate(seg_steps):
            seg = np.linspace(edges[i], edges[i + 1], cnt + 1, dtype=np.float64)
            pts_out.extend(seg[1:].tolist())
        return np.asarray(pts_out, dtype=np.float64)

    # Piecewise-uniform multi-decade partitioning with exact waveform breakpoints.
    target_steps = (
        min(int(n_steps), cap_steps) if n_steps is not None else min(60, cap_steps)
    )
    if target_steps < 1:
        raise ValueError("n_steps must be at least 1.")

    # Choose initial segment edge: smallest non-zero breakpoint or multi-decade anchor.
    decade_edges: list[float] = []
    t_anchor = (
        min(clean_bps[0], dur)
        if clean_bps
        else (dur / 1000.0 if dur >= 1.0 else dur / 100.0)
    )
    t_cur = t_anchor
    while t_cur < dur * (1.0 - 1.0e-9):
        if t_cur > tol:
            decade_edges.append(t_cur)
        t_cur *= 10.0

    # Merge decade edges and waveform breakpoints, collapsing nearly-duplicate edges.
    raw_edges = sorted({*decade_edges, *clean_bps})
    edges = [0.0]
    for e in raw_edges:
        if e - edges[-1] > tol and dur - e > tol:
            edges.append(e)
    edges.append(dur)

    n_segs = len(edges) - 1
    # If too many segments for target_steps, keep breakpoints first and drop decade edges.
    if n_segs > target_steps:
        edges = [0.0]
        for e in clean_bps[: max(0, target_steps - 1)]:
            if e - edges[-1] > tol and dur - e > tol:
                edges.append(e)
        edges.append(dur)
        n_segs = len(edges) - 1

    # Distribute steps uniformly per segment (aiming for steps_per_decade when n_steps is None).
    if n_steps is None:
        per_seg = max(2, min(int(steps_per_decade), max(2, cap_steps // max(n_segs, 1))))
        seg_counts = [per_seg] * n_segs
        while sum(seg_counts) > cap_steps:
            idx = int(np.argmax(seg_counts))
            if seg_counts[idx] <= 1:
                break
            seg_counts[idx] -= 1
    else:
        base = max(1, target_steps // n_segs)
        seg_counts = [base] * n_segs
        rem = target_steps - sum(seg_counts)
        for i in range(max(0, rem)):
            seg_counts[i % n_segs] += 1

    pts_out = [0.0]
    for i, cnt in enumerate(seg_counts):
        seg = np.linspace(edges[i], edges[i + 1], cnt + 1, dtype=np.float64)
        pts_out.extend(seg[1:].tolist())
    return np.asarray(pts_out, dtype=np.float64)


def _first_crossing_time_s(
    times_s: np.ndarray,
    temps_c: np.ndarray,
    limit_c: float | None,
) -> float | None:
    """Return linearly interpolated first time ``temps_c`` reaches ``limit_c``, or None."""
    if limit_c is None or not math.isfinite(limit_c) or len(times_s) == 0:
        return None
    if float(temps_c[0]) >= limit_c:
        return float(times_s[0])
    for i in range(1, len(times_s)):
        t_hi = float(temps_c[i])
        if t_hi >= limit_c:
            t_lo = float(temps_c[i - 1])
            dt = float(times_s[i] - times_s[i - 1])
            if t_hi > t_lo and dt > 0.0:
                frac = (limit_c - t_lo) / (t_hi - t_lo)
                return float(times_s[i - 1] + frac * dt)
            return float(times_s[i])
    return None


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
    contact_nodes: np.ndarray
    cell_weights: np.ndarray


_EPAD_PIN_NAMES: frozenset[str] = frozenset({"EP", "EPAD", "TAB", "PAD", "THERMAL", "GND_PAD", "0"})


def _effective_epad_pin_names() -> frozenset[str]:
    extra = get_ota_domain("thermal_packages").get("epad_pin_names")
    return _EPAD_PIN_NAMES | frozenset(extra) if extra else _EPAD_PIN_NAMES


def _contact_pads(pads: Sequence[Pad], layer: str, layers: Sequence[str]) -> list[Pad]:
    """Select copper on the mounting face, including through-hole lands."""
    indices = {name: i for i, name in enumerate(layers)}
    outer = layer in (layers[0], layers[-1])
    selected = []
    for pad in pads:
        if not pad.is_conductive:
            continue
        if pad.layer != layer and not (outer and is_multilayer_pad(pad, indices)):
            continue
        if pad.copper_polygons:
            # Plated pads may have different copper outlines on each face.
            face = tuple(
                cp for cp in pad.copper_polygons if cp.layer == layer or cp.layer not in indices
            )
            if not face:
                continue
            if len(face) != len(pad.copper_polygons):
                pad = replace(pad, copper_polygons=face)
        selected.append(pad)
    return selected


_MECHANICAL_PIN_RE = re.compile(
    r"^(?:MH\d*|MOUNT\d*|SHIELD\d*|SHELL\d*|CASE\d*|PEG\d*|NPTH\d*|FIX\d*|M\d+)$",
    re.I,
)


def _is_mechanical_only_pad(pad: Any) -> bool:
    """Return True if a pad is a non-conductive / NPTH / mechanical mounting pin."""
    if not getattr(pad, "is_conductive", True) or getattr(pad, "is_placeholder", False):
        return True
    pin_str = str(getattr(pad, "pin", "") or "").strip()
    net_str = str(getattr(pad, "net", "") or "").strip()
    return bool(pin_str and _MECHANICAL_PIN_RE.match(pin_str) and not net_str)


def _pad_land_polygon(pad: Pad) -> BaseGeometry | None:
    """Return 2D polygonal copper land for a single pad with drill holes subtracted."""
    if pad.copper_polygons:
        land = shapely.union_all([to_polygon_geom(cp) for cp in pad.copper_polygons])
    else:
        land = to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
    if len(pad.drill_outline_mm) >= 3:
        land = land.difference(extract_polygonal(Polygon(pad.drill_outline_mm)))
    elif pad.drill_mm > 0:
        land = land.difference(to_polygon_geom((pad.x_mm, pad.y_mm, pad.drill_mm / 2)))
    return land if land.area > 0.0 else None


def _pad_contact_wkb_hex(pads: Sequence[Pad], epad: Pad | None) -> str | None:
    """Preserve all physical solder contacts (EPAD/Tab + peripheral leads), excluding mechanical-only pads.

    Preserves disconnected lands and cutouts, counting overlapping copper only once.
    When an EPAD/Tab is present, peripheral electrical solder pads are retained rather than
    discarded so heat conduction through both the EPAD/Tab and electrical leads is represented.
    """
    selected: list[Pad] = [p for p in pads if not _is_mechanical_only_pad(p)]
    if epad is not None and epad not in selected and not _is_mechanical_only_pad(epad):
        selected.append(epad)
    if not selected and epad is not None:
        selected = [epad]
    lands = []
    for pad in selected:
        land = _pad_land_polygon(pad)
        if land is not None:
            lands.append(land)
    return shapely.union_all(lands).wkb_hex if lands else None


_BGA_HINT_RE = re.compile(r"(?:BGA|WLCSP|CSP|FBGA|LFBGA|TFBGA|PBGA|VFBGA|UFBGA)", re.I)


def _is_bga_pad_array(
    pads: Sequence[Pad],
    *,
    footprint: str = "",
    package_family: str | None = None,
) -> bool:
    """Detect whether a mounting-face pad array represents a BGA/CSP ball grid."""
    if len(pads) < 4:
        return False
    hint = f"{footprint or ''} {package_family or ''}"
    if _BGA_HINT_RE.search(hint):
        return True
    if len(pads) < 9:
        return False
    # Geometric heuristic: >= 3 distinct X and >= 3 distinct Y grid lines with interior balls.
    xs = np.array([float(p.x_mm) for p in pads], dtype=np.float64)
    ys = np.array([float(p.y_mm) for p in pads], dtype=np.float64)
    span_x = float(xs.max() - xs.min())
    span_y = float(ys.max() - ys.min())
    if span_x <= 0.0 or span_y <= 0.0:
        return False
    tol = max(0.05, 0.04 * min(span_x, span_y))
    ux = np.unique(np.round(xs / tol))
    uy = np.unique(np.round(ys / tol))
    if len(ux) < 3 or len(uy) < 3:
        return False
    # Check that pads are roughly square/circular (aspect ratio <= 1.6) and interior pads exist.
    aspects = [
        max(float(p.width_mm), float(p.height_mm)) / max(min(float(p.width_mm), float(p.height_mm)), 1e-6)
        for p in pads
        if float(p.width_mm) > 0.0 and float(p.height_mm) > 0.0
    ]
    if not aspects or float(np.median(aspects)) > 1.6:
        return False
    xmin, xmax = float(xs.min()), float(xs.max())
    ymin, ymax = float(ys.min()), float(ys.max())
    interior = np.sum(
        (xs > xmin + 0.15 * span_x)
        & (xs < xmax - 0.15 * span_x)
        & (ys > ymin + 0.15 * span_y)
        & (ys < ymax - 0.15 * span_y)
    )
    return int(interior) >= 1


def extract_typed_pad_contacts(
    pads: Sequence[Pad],
    epad: Pad | None,
    *,
    footprint: str = "",
    package_family: str | None = None,
    die_shadow_ratio: float = 0.5,
) -> PadContactGroups:
    """Split mounting-face pads into typed contact groups for EPAD, peripheral leads, and BGA balls."""
    electrical: list[Pad] = [p for p in pads if not _is_mechanical_only_pad(p)]
    if epad is not None and epad not in electrical and not _is_mechanical_only_pad(epad):
        electrical.append(epad)
    if not electrical:
        return PadContactGroups(package_kind="generic")

    if epad is None and _is_bga_pad_array(
        electrical, footprint=footprint, package_family=package_family
    ):
        xs = np.array([float(p.x_mm) for p in electrical], dtype=np.float64)
        ys = np.array([float(p.y_mm) for p in electrical], dtype=np.float64)
        cx = 0.5 * (float(xs.min()) + float(xs.max()))
        cy = 0.5 * (float(ys.min()) + float(ys.max()))
        hx = max(0.5 * (float(xs.max()) - float(xs.min())), 1.0e-6)
        hy = max(0.5 * (float(ys.max()) - float(ys.min())), 1.0e-6)
        ratio = min(max(float(die_shadow_ratio), 0.15), 0.85)
        inner_lands: list[BaseGeometry] = []
        outer_lands: list[BaseGeometry] = []
        radii: list[float] = []
        scored: list[tuple[float, BaseGeometry]] = []
        for p in electrical:
            land = _pad_land_polygon(p)
            if land is None:
                continue
            radii.append(math.sqrt(land.area / math.pi))
            nx_d = abs(float(p.x_mm) - cx) / hx
            ny_d = abs(float(p.y_mm) - cy) / hy
            d_inf = max(nx_d, ny_d)
            scored.append((d_inf, land))
            if d_inf <= ratio + 1.0e-9:
                inner_lands.append(land)
            else:
                outer_lands.append(land)
        # Ensure both die-shadow and perimeter zones are populated when >= 4 balls exist.
        if (not inner_lands or not outer_lands) and len(scored) >= 4:
            scored.sort(key=lambda item: item[0])
            split = max(1, min(len(scored) - 1, int(round(len(scored) * ratio * ratio))))
            inner_lands = [item[1] for item in scored[:split]]
            outer_lands = [item[1] for item in scored[split:]]
        inner_u = shapely.union_all(inner_lands) if inner_lands else None
        outer_u = shapely.union_all(outer_lands) if outer_lands else None
        return PadContactGroups(
            package_kind="bga",
            bga_inner_wkb_hex=inner_u.wkb_hex if inner_u is not None and inner_u.area > 0 else None,
            bga_outer_wkb_hex=outer_u.wkb_hex if outer_u is not None and outer_u.area > 0 else None,
            bga_inner_count=len(inner_lands),
            bga_outer_count=len(outer_lands),
            bga_mean_pad_radius_mm=float(np.mean(radii)) if radii else 0.15,
        )

    if epad is not None:
        epad_land = _pad_land_polygon(epad)
        lead_lands: list[BaseGeometry] = []
        lead_wkbs: list[str] = []
        for p in electrical:
            if p is epad:
                continue
            land = _pad_land_polygon(p)
            if land is not None:
                lead_lands.append(land)
                lead_wkbs.append(land.wkb_hex)
        lead_u = shapely.union_all(lead_lands) if lead_lands else None
        return PadContactGroups(
            package_kind="epad_leads",
            epad_wkb_hex=epad_land.wkb_hex if epad_land is not None else None,
            epad_area_mm2=float(epad_land.area) if epad_land is not None else 0.0,
            lead_wkb_hex=lead_u.wkb_hex if lead_u is not None and lead_u.area > 0 else None,
            lead_count=len(lead_lands),
            lead_area_mm2=float(lead_u.area) if lead_u is not None else 0.0,
            lead_pad_wkbs=tuple(lead_wkbs),
        )

    lead_lands = []
    lead_wkbs = []
    for p in electrical:
        land = _pad_land_polygon(p)
        if land is not None:
            lead_lands.append(land)
            lead_wkbs.append(land.wkb_hex)
    lead_u = shapely.union_all(lead_lands) if lead_lands else None
    pkg_kind: Literal["leaded", "generic"] = "leaded" if len(lead_lands) >= 2 else "generic"
    return PadContactGroups(
        package_kind=pkg_kind,
        lead_wkb_hex=lead_u.wkb_hex if lead_u is not None and lead_u.area > 0 else None,
        lead_count=len(lead_lands),
        lead_area_mm2=float(lead_u.area) if lead_u is not None else 0.0,
        lead_pad_wkbs=tuple(lead_wkbs),
    )


def detect_epad_pad(ref_pads: Sequence[Any], comp: Any | None = None) -> Any | None:
    """Detect an exposed thermal pad or power tab among a component's pads, if present.

    Supports both >=5-lead EPAD packages (QFN/DFN/eSOP/VQFN) and 3-4-lead power tab
    packages (SOT-89, SOT-223, TO-252/DPAK, TO-263/D2PAK) regardless of pad net
    (GND or non-GND such as VOUT/VIN/Drain/SW). 2-pin packages (e.g. SMA diodes,
    chip resistors) never return an EPAD.
    """
    electrical_pads = [p for p in ref_pads if not _is_mechanical_only_pad(p)]
    if len(electrical_pads) < 3:
        return None
    areas = [max(float(p.width_mm), 0.0) * max(float(p.height_mm), 0.0) for p in electrical_pads]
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

    cand = electrical_pads[max_idx]
    pin_str = str(getattr(cand, "pin", "") or "").strip().upper()
    if pin_str in _effective_epad_pin_names():
        return cand

    # 3-4 lead power tab packages (SOT-89, SOT-223, TO-252/DPAK, TO-263):
    # require a physically substantial tab (>= 0.8 mm^2 and >= 2.5x median lead area).
    if len(electrical_pads) < 5:
        if a_max >= 0.8 and a_max >= 2.5 * a_med:
            return cand
        return None

    if pin_str == str(len(electrical_pads)):
        return cand

    # Check if the large pad sits near the component / pad-array centroid (center EPAD).
    xs = [float(p.x_mm) for p in electrical_pads]
    ys = [float(p.y_mm) for p in electrical_pads]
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
    # Also accept a prominent tab whose area is >= 4x median lead area.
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


def extract_stackup_layer_thermal_k(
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
    component_area_refs: frozenset[str] = frozenset(),
    solids_by_refdes: Mapping[str, Sequence[Solid3D]] | None = None,
    board_surface: BoardSurface3D | None = None,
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
            selected = dev.selected_dissipation_w
            if selected is None or float(selected) <= 0.0:
                continue
            merged[dev.refdes] = (float(selected), dev)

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
        if pad.refdes and pad.is_conductive:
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

        layer_pads = _contact_pads(ref_pads, target_layer, layer_names)
        epad_pad = _detect_epad_pad(layer_pads, comp)

        pkg_family = getattr(dev_intent, "package_family", None) if dev_intent is not None else None
        footprint_str = (comp.footprint_name or comp.footprint) if comp is not None else ""
        explicit_tpl = None
        if pkg_family and pkg_family.strip() and pkg_family.strip().lower() != "custom":
            try:
                explicit_tpl = get_package_template(pkg_family.strip())
            except KeyError:
                explicit_tpl = None

        spec_match = match_component_spec(component=comp) if comp is not None else None
        resolved = resolve_component_thermal_spec(
            footprint_str,
            pad_count=len(layer_pads) if layer_pads else None,
            spec_match=spec_match,
            component=comp,
            has_large_center_pad=epad_pad is not None,
        )
        template = (
            explicit_tpl
            if explicit_tpl is not None
            else (
                resolved.template
                if resolved is not None
                else _lookup_package_template(
                    package_family=pkg_family,
                    footprint=footprint_str,
                    pad_count=len(layer_pads) if layer_pads else None,
                    has_large_center_pad=epad_pad is not None,
                )
            )
        )

        theta_jb = getattr(dev_intent, "theta_jb_c_per_w", None) if dev_intent is not None else None
        theta_jc = getattr(dev_intent, "theta_jc_c_per_w", None) if dev_intent is not None else None
        heatsink_rth = (
            getattr(dev_intent, "heatsink_rth_c_per_w", None) if dev_intent is not None else None
        )
        heatsink_fin_density = (
            getattr(dev_intent, "heatsink_fin_density_per_cm", None)
            if dev_intent is not None
            else None
        )
        heatsink_k = (
            getattr(dev_intent, "heatsink_conductivity_w_per_mk", None)
            if dev_intent is not None
            else None
        )
        heatsink_fin_height = (
            getattr(dev_intent, "heatsink_fin_height_mm", None)
            if dev_intent is not None
            else None
        )
        tj_max = getattr(dev_intent, "tj_max_c", None) if dev_intent is not None else None
        theta_ja = getattr(dev_intent, "theta_ja_c_per_w", None) if dev_intent is not None else None
        is_pad_flux = (
            dev_intent is not None and getattr(dev_intent, "thermal_source", None) == "pad_flux"
        )
        is_passive_body = resolved is not None and (
            resolved.thermal_model_status == "passive_body_model" or resolved.temp_type == "body"
        )
        body_area_mm2: float | None = None

        if is_pad_flux:
            # Explicit pad-heat-only mode: inject directly into solder contacts with no 2R/Tj.
            theta_jb = None
            theta_jc = None
            theta_ja = None
            heatsink_rth = None
            tj_max = None
        elif (
            resolved is not None and resolved.thermal_model_status == "theta_ja_only_no_2r"
            and (theta_jb is None or theta_jc is None)
        ):
            # Preserve the published limit as metadata even though there is
            # no junction to evaluate against that limit.
            theta_jb = theta_jc = heatsink_rth = None
            if tj_max is None:
                tj_max = resolved.tj_max_c
            if theta_ja is None:
                theta_ja = resolved.theta_ja_c_per_w
        elif is_passive_body:
            # V3: passives/connectors NEVER fabricate 2R or tj_max from templates.
            if theta_ja is None and resolved is not None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
            tj_max = None
        elif explicit_tpl is not None:
            same_resolved = (
                resolved is not None
                and resolved.package_family == explicit_tpl.package_family
                and not resolved.pad_heat_only
            )
            if theta_jb is None:
                theta_jb = (
                    float(resolved.theta_jb_c_per_w)
                    if (same_resolved and resolved.theta_jb_c_per_w is not None)
                    else float(explicit_tpl.theta_jb_c_per_w)
                )
            if theta_jc is None:
                theta_jc = (
                    float(resolved.theta_jc_top_c_per_w)
                    if (same_resolved and resolved.theta_jc_top_c_per_w is not None)
                    else float(explicit_tpl.theta_jc_top_c_per_w)
                )
            if tj_max is None:
                if resolved is not None and resolved.tj_max_c is not None:
                    tj_max = float(resolved.tj_max_c)
                elif resolved is None or resolved.temp_limit_status != "passive_rating_verified":
                    tj_max = float(explicit_tpl.default_tj_max_c)
            if theta_ja is None and resolved is not None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
        elif resolved is not None:
            # Honor V1 (theta_ja_only_no_2r -> pad_heat_only, no fabricated 2R),
            # V3 (passives -> no 2R, no tj_max), and V6 (operating_max_c != abs_max_c).
            if theta_jb is None and resolved.theta_jb_c_per_w is not None:
                theta_jb = float(resolved.theta_jb_c_per_w)
            if theta_jc is None and resolved.theta_jc_top_c_per_w is not None:
                theta_jc = float(resolved.theta_jc_top_c_per_w)
            if tj_max is None and resolved.tj_max_c is not None:
                tj_max = float(resolved.tj_max_c)
            if theta_ja is None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
        elif template is not None:
            if theta_jb is None:
                theta_jb = float(template.theta_jb_c_per_w)
            if theta_jc is None:
                theta_jc = float(template.theta_jc_top_c_per_w)
            if tj_max is None:
                tj_max = float(template.default_tj_max_c)

        # V6: never allow an explicit DevicePowerIntent.tj_max_c to raise a manufacturer limit.
        if tj_max is not None and resolved is not None and not is_pad_flux and not is_passive_body:
            mfg_limits = [
                float(v)
                for v in (resolved.operating_max_c, resolved.abs_max_c)
                if v is not None
            ]
            if (
                resolved.tj_max_c is not None
                and resolved.temp_limit_status != "template_default_estimate"
            ):
                mfg_limits.append(float(resolved.tj_max_c))
            if mfg_limits:
                tj_max = min(float(tj_max), *mfg_limits)

        ref_3d_solids = solids_by_refdes.get(refdes) if solids_by_refdes else None
        if ref_3d_solids:
            measured_ext_mm2 = sum(
                solid_exterior_area_mm2(s, board_surface) for s in ref_3d_solids
            )
            if measured_ext_mm2 > 0.0:
                body_area_mm2 = float(measured_ext_mm2)
        if body_area_mm2 is None and template is not None:
            bl_mm, bw_mm = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            h_pkg_mm = min(1.5, 0.35 * math.sqrt(max(bl_mm * bw_mm, 1.0)))
            body_area_mm2 = float(bl_mm * bw_mm + 2.0 * (bl_mm + bw_mm) * h_pkg_mm)

        block = refdes in component_area_refs
        block_contact = None
        footprint_pads = [
            p for p in layer_pads if not _is_mechanical_only_pad(p) and not p.is_footprint_via
        ] if block else ref_pads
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
        elif footprint_pads:
            pad_xs: list[float] = []
            pad_ys: list[float] = []
            for p in footprint_pads:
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
                    pad_xs.extend((p.x_mm - hw, p.x_mm + hw, p.x_mm + hw, p.x_mm - hw))
                    pad_ys.extend((p.y_mm - hh, p.y_mm - hh, p.y_mm + hh, p.y_mm + hh))
            minx, maxx = min(pad_xs), max(pad_xs)
            miny, maxy = min(pad_ys), max(pad_ys)
            if block and comp is not None and abs(comp.angle_deg % 90) > 1.e-8:
                # Project the actual face lands into the placement frame.
                # A board-axis envelope spreads a diagonal package over its
                # empty corners and can nearly double the footprint area.
                angle = math.radians(comp.angle_deg)
                cos_a, sin_a = math.cos(angle), math.sin(angle)
                axes = np.array([[cos_a, -sin_a], [sin_a, cos_a]])
                local = np.column_stack((pad_xs, pad_ys)) @ axes
                left, bottom = local.min(axis=0)
                right, top = local.max(axis=0)
                box_points = np.array([
                    [left, bottom], [right, bottom], [right, top], [left, top]
                ])
                block_contact = Polygon(box_points @ axes.T)
                minx, miny, maxx, maxy = block_contact.bounds
            if not block and template is not None:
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

        if block:
            # A prescribed board heat block has no junction or top path,
            # even when the package name happens to match a 2R template.
            theta_jb = theta_jc = theta_ja = heatsink_rth = epad_region = None
            contact_wkb = block_contact.wkb_hex if block_contact is not None else None
            pad_groups = None
            theta_jc_bot = psi_jt = psi_jb = None
            interconnect_cfg = None
        else:
            contact_wkb = _pad_contact_wkb_hex(layer_pads, epad_pad)
            pad_groups = extract_typed_pad_contacts(
                layer_pads,
                epad_pad,
                footprint=footprint_str,
                package_family=template.package_family if template is not None else pkg_family,
            )
            # Only flow verified multi-node thermal metadata when junction model is enabled (V1/V3).
            if theta_jb is not None and not is_pad_flux and not is_passive_body:
                resolved_ok = resolved is not None and not resolved.pad_heat_only
                dev_rjc_bot = getattr(dev_intent, "theta_jc_bottom_c_per_w", None) if dev_intent is not None else None
                dev_psi_jt = getattr(dev_intent, "psi_jt_c_per_w", None) if dev_intent is not None else None
                dev_psi_jb = getattr(dev_intent, "psi_jb_c_per_w", None) if dev_intent is not None else None
                theta_jc_bot = (
                    dev_rjc_bot
                    if dev_rjc_bot is not None
                    else (resolved.theta_jc_bottom_c_per_w if resolved_ok else None)
                )
                psi_jt = (
                    dev_psi_jt
                    if dev_psi_jt is not None
                    else (resolved.psi_jt_c_per_w if resolved_ok else None)
                )
                psi_jb = (
                    dev_psi_jb
                    if dev_psi_jb is not None
                    else (resolved.psi_jb_c_per_w if resolved_ok else None)
                )
                base_ic = estimate_epad_via_wick_interconnect(board, pad_groups)
                dev_ic = getattr(dev_intent, "interconnect", None) if dev_intent is not None else None
                interconnect_cfg = merge_interconnect_config(base_ic, dev_ic)
            else:
                theta_jc_bot = psi_jt = psi_jb = None
                interconnect_cfg = None
        dev_ic_mode = getattr(dev_intent, "interconnect_mode", None) if dev_intent is not None else None
        sources.append(
            HeatSourceSpec(
                name=refdes,
                layer=target_layer,
                region=region,
                power_w=power_w,
                theta_jb_c_per_w=float(theta_jb) if theta_jb is not None else None,
                theta_jc_c_per_w=float(theta_jc) if theta_jc is not None else None,
                heatsink_rth_c_per_w=float(heatsink_rth) if heatsink_rth is not None else None,
                heatsink_fin_density_per_cm=(
                    float(heatsink_fin_density) if heatsink_fin_density is not None else None
                ),
                heatsink_conductivity_w_per_mk=(
                    float(heatsink_k) if heatsink_k is not None else None
                ),
                heatsink_fin_height_mm=(
                    float(heatsink_fin_height) if heatsink_fin_height is not None else None
                ),
                tj_max_c=float(tj_max) if tj_max is not None else None,
                body_area_mm2=body_area_mm2,
                epad_region=epad_region,
                theta_ja_c_per_w=float(theta_ja) if theta_ja is not None else None,
                jesd51_footprint_coupling=bool(
                    theta_jb is not None
                    and (
                        dev_ic_mode == "legacy_2r"
                        or pad_groups is None
                        or pad_groups.package_kind == "generic"
                    )
                ),
                contact_wkb_hex=contact_wkb,
                uniform_component_area=block,
                theta_jc_bottom_c_per_w=float(theta_jc_bot) if theta_jc_bot is not None else None,
                psi_jt_c_per_w=float(psi_jt) if psi_jt is not None else None,
                psi_jb_c_per_w=float(psi_jb) if psi_jb is not None else None,
                pad_groups=pad_groups,
                interconnect=interconnect_cfg,
                package_family=template.package_family if template is not None else pkg_family,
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
        return np.zeros_like(area, dtype=np.float64)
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
            if region.geom_type == "MultiPolygon" and len(region.geoms) >= 16:
                # Reuse the exact polygon integral used for the copper foil.
                # Summing contour segments is linear in the number of pads.
                area = _polygon_cell_areas(region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
                area[area < 1e-12] = 0.0
                return _normalize_overlap_area(area, board_area_fraction)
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

    mask = terminal_to_mask(region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
    if not np.any(mask):
        return np.zeros((len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
    return _normalize_overlap_area(mask.astype(np.float64), board_area_fraction)


def _coerce_contact_region(region: Any) -> Any:
    """Convert circle (cx, cy, r) or polygon point sequence to Shapely geometry when needed."""
    if isinstance(region, BaseGeometry):
        return region
    if (
        isinstance(region, (tuple, list))
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        return tuple(float(v) for v in region)
    if (
        isinstance(region, (tuple, list))
        and len(region) == 3
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, r = (float(v) for v in region)
        if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(r) and r > 0.0):
            raise ValueError("Circular chassis contact requires finite (cx, cy, r) with r > 0.")
        return Point(cx, cy).buffer(r, quad_segs=32)
    if (
        isinstance(region, (tuple, list))
        and len(region) >= 3
        and all(
            isinstance(pt, (tuple, list))
            and len(pt) == 2
            and isinstance(pt[0], (int, float))
            and isinstance(pt[1], (int, float))
            for pt in region
        )
    ):
        poly = Polygon([(float(pt[0]), float(pt[1])) for pt in region])
        if not poly.is_valid:
            poly = poly.buffer(0.0)
        return poly
    return region


def _contact_region_cache_key(region: Any) -> Any:
    """Return a hashable canonical cache key for a contact region."""
    geom = _coerce_contact_region(region)
    return geom.wkb if isinstance(geom, BaseGeometry) else geom


def _region_overlap_areas_mm2(
    region: Any,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    board_area_fraction: np.ndarray | None = None,
) -> np.ndarray:
    """Exact 2D cell-overlap areas (mm^2) for area-based Robin contacts (e.g. TIM pads)."""
    geom = _coerce_contact_region(region)
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    area = np.zeros((ny, nx), dtype=np.float64)
    if (
        isinstance(geom, tuple)
        and len(geom) == 4
        and all(isinstance(v, (int, float)) for v in geom)
    ):
        cx, cy, w, h = (float(v) for v in geom)
        if w > 0.0 and h > 0.0:
            area = _box_overlap_area_mm2(cx, cy, w, h, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
    elif isinstance(geom, BaseGeometry) and not geom.is_empty and float(geom.area) > 0.0:
        minx, miny, maxx, maxy = (float(v) for v in geom.bounds)
        x_lo = x_coords_mm - 0.5 * dx_mm
        x_hi = x_coords_mm + 0.5 * dx_mm
        y_lo = y_coords_mm - 0.5 * dy_mm
        y_hi = y_coords_mm + 0.5 * dy_mm
        cols = np.flatnonzero((x_hi > minx) & (x_lo < maxx))
        rows = np.flatnonzero((y_hi > miny) & (y_lo < maxy))
        if len(rows) > 0 and len(cols) > 0:
            rr, cc = np.meshgrid(rows, cols, indexing="ij")
            boxes = shapely.box(
                x_lo[cc].ravel(),
                y_lo[rr].ravel(),
                x_hi[cc].ravel(),
                y_hi[rr].ravel(),
            )
            area[rr.ravel(), cc.ravel()] = shapely.area(shapely.intersection(boxes, geom))
    else:
        mask = terminal_to_mask(geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
        area = mask.astype(np.float64) * (dx_mm * dy_mm)

    if board_area_fraction is not None:
        max_cell_mm2 = board_area_fraction * (dx_mm * dy_mm)
        area = np.minimum(area, max_cell_mm2)
    area[area < 1.0e-12] = 0.0
    return area


class _RailFoilCoupling:
    """Gather temperatures and scatter losses using the SAME geometric incidence."""

    def __init__(self, model, rail, src, dst):
        self.model, self.rail, self.src, self.dst = model, rail, src, dst
        self.sec_idx = np.searchsorted(model.sec_all_nodes, dst)

    def at_temperature(self, fragment_c):
        if not len(self.src) or fragment_c is None:
            return self.rail
        rail = copy.copy(self.rail)
        rail.mesh = replace(rail.mesh, piece_temperature_c=(self.src, fragment_c[self.sec_idx]))
        return rail

    def trace_temperature(self, grid_c, fragment_c):
        """Project temperatures for legacy consumers with a single destination per cell."""
        if fragment_c is None or not len(self.src):
            return grid_c
        out = np.array(grid_c, copy=True)
        live = self.rail.active_copper_flags[self.src]
        out[tuple(self.rail.copper_coords[self.src[live]].T)] = fragment_c[self.sec_idx[live]]
        return out

    def losses(self, rail, ir, temperature):
        """Partition the same condensed branch quadratic forms as project_edge_power."""
        if not len(self.src):
            return None
        if ir.node_joule_power_w is not None:
            return np.bincount(
                self.sec_idx, weights=ir.node_joule_power_w[self.src],
                minlength=len(self.model.sec_all_nodes),
            )
        if ir.solver_used.startswith(("trace_", "schur_")):
            # Refined submodels integrate a different physical operator. Their
            # raster is exact for a cell with one active thermal destination.
            # Never manufacture individual branch watts from coarse voltages.
            shape = rail.copper_mask.shape
            all_cells = np.ravel_multi_index(rail.copper_coords.T, shape)
            active = rail.active_copper_flags
            destination = np.full(rail.n_copper, -1)
            destination[self.src] = self.sec_idx
            selected = np.unique(all_cells[self.src[active[self.src]]])
            active_ids = np.flatnonzero(active & np.isin(all_cells, selected))
            keys = np.unique(np.stack((all_cells[active_ids], destination[active_ids]), axis=1), axis=0)
            if np.any(np.diff(keys[:, 0]) == 0):
                raise ValueError("Split-cell refined loss requires fragment-resolved ROI output.")
            return np.bincount(keys[:, 1], weights=ir.joule_power_map_w.ravel()[keys[:, 0]],
                               minlength=len(self.model.sec_all_nodes))
        _, gx, gy, gv, _ = rail.update_sigma(temperature)
        g = np.concatenate((gx, gy, gv))[rail.edge_active]
        voltage = ir.node_voltage_v
        power = g * (voltage[rail.eu] - voltage[rail.ev])**2
        node_w = np.zeros(rail.n_copper)
        shared = rail.owner_in < 0
        n = len(shared)
        planar = power[:n]
        np.add.at(node_w, rail.eu_in[shared], .5*planar[shared])
        np.add.at(node_w, rail.ev_in[shared], .5*planar[shared])
        np.add.at(node_w, rail.owner_in[~shared], planar[~shared])
        if len(rail.u_via):
            barrel = np.zeros(len(rail.u_via))
            barrel[rail.edge_active[rail.n_inplane_edges:]] = power[n:]
            for via in rail.via_meta:
                for seg in via.segments:
                    w = barrel[seg.edge_start:seg.edge_end] * (.5/len(seg.traversed_layers))
                    # Intermediate non-contact dielectric rows retain their projected heat.
                    for nodes in (seg.u_cells, seg.v_cells):
                        for layer in (seg.l_a, seg.l_b):
                            # Both footprints contribute on each contacted end layer.
                            reach = seg.u_cells if layer == seg.l_a else seg.v_cells
                            if np.array_equal(rail.copper_coords[nodes, 1:], rail.copper_coords[reach, 1:]):
                                np.add.at(node_w, reach, w)
                            elif nodes is reach:
                                np.add.at(node_w, nodes, w)
        return np.bincount(self.sec_idx, weights=node_w[self.src],
                           minlength=len(self.model.sec_all_nodes))


def _model_transaction(method):
    """Keep one owner's mutable hierarchy, solutions and transient state together."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)

    return locked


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

    @_model_transaction
    def _solve_spd(
        self,
        matrix: csr_matrix,
        rhs: np.ndarray,
        *,
        x0: np.ndarray | None = None,
        rtol_override: float | None = None,
    ) -> tuple[np.ndarray, str, float]:
        """Solve SPD thermal linear system via cached LU-preconditioned CG or Ruge-Stuben AMG."""
        n = int(matrix.shape[0])
        if n == 0:
            return np.zeros(0, dtype=np.float64), "spsolve", 0.0
        rhs_arr = np.asarray(rhs, dtype=np.float64)
        rhs_norm = float(np.linalg.norm(rhs_arr))
        if rhs_norm == 0.0:
            return np.zeros(n, dtype=np.float64), "spsolve", 0.0
        rtol = float(rtol_override if rtol_override is not None else self._spd_solver.rtol)

        # Fast Red-Black Z-Line Schur Complement + 3D Multigrid on rectangular >=30k grids
        # (eliminates vertical stackup anisotropy in-place and updates radiation diagonals in O(N)).
        if (
            self.solver in {"auto", "pcg"}
            and n >= 30_000
            and n == self.n_total
            and len(self.sec_all_nodes) == 0
            and self.n_solid_voxels == 0
            and self.n_voxel_nodes == 0
            and not self._has_multi_node
            and self._n_pkg_nodes <= 64
        ):
            hier = self._schur_hierarchy
            if hier is None or self._schur_shape != matrix.shape or not hier.try_update_diagonal(
                matrix
            ):
                st = _extract_3d_stencil_arrays(matrix)
                hier = None
                if st is not None:
                    try:
                        # Coarse LU can fail even when the full operator is usable.
                        hier = _BuiltinSchurStencilHierarchy(matrix, st)
                    except (RuntimeError, ArithmeticError):
                        hier = None
                self._schur_hierarchy = hier
                self._schur_shape = matrix.shape if hier is not None else None
            if hier is not None:
                try:
                    sol, _iters, _rel_err = hier._solve_one_exact(
                        matrix, rhs_arr, x0, 200, rtol
                    )
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    if np.all(np.isfinite(sol)) and res_norm <= max(
                        1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12)
                    ):
                        return sol, "pcg", res_norm
                except ArithmeticError:
                    self._schur_hierarchy = None
                    self._schur_shape = None

        # Split foil adds irregular secondary nodes. MMD on A + A.T can create
        # very dense fronts there. COLAMD changes only the elimination order.
        # Keep the regular-grid ordering for models without split cells.
        ordering = (
            "COLAMD" if (len(self.sec_all_nodes) or self.n_solid_voxels) else "MMD_AT_PLUS_A"
        )
        geometric = (
            n >= 30_000
            and self.n_solid_voxels == 0
            and (isinstance(self._lu_factor, GridFactor) or direct_fits(self, n))
        )
        if self.solver in {"auto", "spsolve", "direct"} and (
            geometric or n < 30_000 or (self.solver != "auto" and n <= 135_000)
        ):
            rebuilt_lu = False
            if self._lu_factor is None or self._lu_shape != matrix.shape:
                try:
                    lu = (GridFactor(self, matrix) if geometric
                          else _scipy_splu(matrix.tocsc(), permc_spec=ordering))
                    self._lu_factor = lu
                    self._lu_precond = _LinearOperator((n, n), matvec=lu.solve, dtype=np.float64)
                    self._lu_shape = matrix.shape
                    rebuilt_lu = True
                except Exception:
                    self._lu_factor = None
                    self._lu_precond = None
                    self._lu_shape = None
            if self._lu_factor is not None:
                if rebuilt_lu:
                    sol = np.asarray(self._lu_factor.solve(rhs_arr), dtype=np.float64)
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    if np.all(np.isfinite(sol)) and res_norm <= max(1.0e-10, 1.0e-7 * rhs_norm):
                        return sol, "spsolve", res_norm
                else:
                    sol, info = _scipy_cg(
                        matrix,
                        rhs_arr,
                        x0=x0,
                        M=self._lu_precond,
                        rtol=rtol,
                        atol=0.0,
                        maxiter=30,
                    )
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    if (
                        info == 0
                        and np.all(np.isfinite(sol))
                        and res_norm <= max(1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12))
                    ):
                        return np.asarray(sol, dtype=np.float64), "spsolve", res_norm
                    # Diagonal shifted too far; refactor on current matrix once.
                    try:
                        lu = (GridFactor(self, matrix) if geometric
                              else _scipy_splu(matrix.tocsc(), permc_spec=ordering))
                        self._lu_factor = lu
                        self._lu_precond = _LinearOperator(
                            (n, n), matvec=lu.solve, dtype=np.float64
                        )
                        self._lu_shape = matrix.shape
                        sol = np.asarray(lu.solve(rhs_arr), dtype=np.float64)
                        res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                        if np.all(np.isfinite(sol)) and res_norm <= max(1e-10, 1e-7 * rhs_norm):
                            return sol, "spsolve", res_norm
                    except Exception:
                        pass

        use_amg = self.solver in {"auto", "pyamg"} and n >= self.amg_threshold
        if use_amg:
            try:
                import pyamg  # type: ignore[import-untyped]
            except ImportError:
                pyamg = None
            if pyamg is not None:
                # A forward sweep on descent and its adjoint on ascent keep
                # the V-cycle symmetric for CG. Avoid two symmetric sweeps
                # per level. Rebuild with the conservative defaults on failure.
                if self._amg_precond is None or self._amg_shape != matrix.shape:
                    self._build_amg(matrix)
                sol, info = _scipy_cg(
                    matrix,
                    rhs_arr,
                    x0=x0,
                    M=self._amg_precond,
                    rtol=rtol,
                    atol=0.0,
                    maxiter=120,
                    callback=lambda _: check_solver_cancelled(),
                )
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                acceptable = (info == 0) and (
                    res_norm <= max(1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12))
                )
                if not acceptable:
                    ml = pyamg.ruge_stuben_solver(matrix.tocsr())
                    self._amg_hierarchy = ml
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
                        callback=lambda _: check_solver_cancelled(),
                    )
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    acceptable = info == 0 and res_norm <= max(
                        1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12)
                    )
                if acceptable and np.all(np.isfinite(sol)):
                    return np.asarray(sol, dtype=np.float64), "pyamg", res_norm
        if n > 200_000 and self.solver == "auto":
            raise RuntimeError("Large thermal grid did not converge with the AMG preconditioner")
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
        next_node = n_grid
        foil_rel_start: dict[int, int] = {}
        n_foil_sec = 0
        for i, graph in foil.items():
            foil_rel_start[i] = n_foil_sec
            n_foil_sec += len(graph.secondary_cells)

        def _rasterize_contact(
            geom: Any,
            layer_i: int,
            clip_mask: np.ndarray | None,
            uniform_area: bool,
        ) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
            w_arr = _region_overlap_weights(geom, x_arr, y_arr, dx_mm, dy_mm, clip_mask)
            hr, hc = np.nonzero(w_arr > 0.0)
            if len(hr) == 0:
                return None
            c_ids = node_id[layer_i, hr, hc]
            c_weights = w_arr[hr, hc]
            c_nodes = c_ids
            if layer_i in foil and isinstance(geom, BaseGeometry):
                graph = foil[layer_i]
                split_ids = node_id[layer_i].ravel()[graph.secondary_cells]
                selected = np.flatnonzero(np.isin(split_ids, c_ids))
                if selected.size:
                    pos = np.searchsorted(c_ids, split_ids[selected])
                    secondary = _contact_intersection_areas(graph.secondary_parts[selected], geom)
                    total = np.zeros(len(c_ids))
                    if uniform_area:
                        total[:] = c_weights * geom.area
                    else:
                        total[pos] = _contact_intersection_areas(
                            graph.primary_parts[selected], geom
                        )
                        np.add.at(total, pos, secondary)
                    hits = (secondary > 0) & (total[pos] > 0.0)
                    if np.any(hits):
                        shares = c_weights[pos[hits]] * secondary[hits] / total[pos[hits]]
                        np.subtract.at(c_weights, pos[hits], shares)
                        np.maximum(c_weights, 0.0, out=c_weights)
                        # Tag secondary foil nodes with negative indices until package nodes finish.
                        sec_tags = -(1 + foil_rel_start[layer_i] + selected[hits])
                        c_nodes = np.r_[c_ids, sec_tags]
                        c_ids = np.r_[c_ids, split_ids[selected[hits]]]
                        c_weights = np.r_[c_weights, shares]
                        w_sum = float(c_weights.sum())
                        if w_sum > 0.0:
                            c_weights /= w_sum
            return c_ids, c_nodes, c_weights

        def _geom_area_mm2(geom: Any, n_cells_fallback: int) -> float:
            if isinstance(geom, BaseGeometry):
                return max(float(geom.area), 1.0e-6)
            if isinstance(geom, tuple) and len(geom) == 4:
                return max(float(geom[2]) * float(geom[3]), 1.0e-6)
            return max(float(n_cells_fallback) * dx_mm * dy_mm, 1.0e-6)

        for src in heat_sources:
            if src.name in voxel_refdes_map:
                s_i = voxel_refdes_map[src.name]
                cur = effective_3d_specs[s_i]
                eff_p = float(src.power_w) if (cur.power_w == 0.0 and src.power_w > 0.0) else cur.power_w
                effective_3d_specs[s_i] = replace(
                    cur,
                    power_w=eff_p,
                    tj_max_c=cur.tj_max_c if cur.tj_max_c is not None else src.tj_max_c,
                    is_powered=True,
                )
                continue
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
            clip_mask = None if src.contact_clipped_to_board else a_board

            # Determine whether to build a compact multi-node interconnect network (<= 4 nodes)
            # or honor legacy JEDEC 2R footprint coupling (jesd51_footprint_coupling=True).
            use_multi_node = (
                src.theta_jb_c_per_w is not None
                and not src.jesd51_footprint_coupling
                and (
                    (
                        src.pad_groups is not None
                        and src.pad_groups.package_kind in {"epad_leads", "bga", "leaded"}
                    )
                    or (src.epad_region is not None and src.contact_wkb_hex is not None)
                    or (src.epad_region is not None and src.interconnect is not None)
                )
            )

            case_emissivity: float | None = None
            if src.case_emissivity is not None:
                case_emissivity = float(src.case_emissivity)
                if not math.isfinite(case_emissivity) or not (0.0 <= case_emissivity <= 1.0):
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} case_emissivity must be finite and in [0, 1]."
                    )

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

                if use_multi_node:
                    cfg = src.interconnect or InterconnectConfig()
                    pg = src.pad_groups
                    j_node_idx = next_node
                    next_node += 1
                    extra_nodes: list[int] = []
                    internal_edges: list[tuple[int, int, float]] = []
                    board_branches: list[_BoardBranchCoupling] = []

                    # Allocate explicit case-top node C_top when a finite positive R_jc_top exists
                    # and heatsink_rth is not an ideal 0 K/W short to ambient.
                    top_node_idx: int | None = None
                    if (
                        theta_jc is not None
                        and theta_jc > 0.0
                        and (hs_rth is None or hs_rth > 0.0)
                    ):
                        top_node_idx = next_node
                        next_node += 1
                        extra_nodes.append(top_node_idx)
                        internal_edges.append((j_node_idx, top_node_idx, 1.0 / theta_jc))

                    pkg_kind = pg.package_kind if pg is not None else "epad_leads"
                    topology: Literal["legacy_2r", "epad_leads", "bga", "leaded"] = "epad_leads"

                    if pkg_kind == "bga" and pg is not None:
                        topology = "bga"
                        inner_geom = (
                            shapely.from_wkb(pg.bga_inner_wkb_hex)
                            if pg.bga_inner_wkb_hex is not None
                            else None
                        )
                        outer_geom = (
                            shapely.from_wkb(pg.bga_outer_wkb_hex)
                            if pg.bga_outer_wkb_hex is not None
                            else None
                        )
                        r_pad_mm = (
                            float(cfg.bga_pad_radius_mm)
                            if cfg.bga_pad_radius_mm is not None
                            else (
                                pg.bga_mean_pad_radius_mm
                                if pg.bga_mean_pad_radius_mm > 0.0
                                else 0.15
                            )
                        )
                        r_ball = compute_bga_ball_resistance_c_per_w(
                            ball_height_mm=cfg.bga_ball_height_mm,
                            pad_radius_mm=r_pad_mm,
                            mid_radius_mm=cfg.bga_mid_radius_mm,
                            solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                            void_fraction=cfg.void_fraction,
                            min_effective_fraction=cfg.min_effective_solder_fraction,
                        )
                        r_ball_nom = compute_bga_ball_resistance_c_per_w(
                            ball_height_mm=cfg.bga_ball_height_mm,
                            pad_radius_mm=r_pad_mm,
                            mid_radius_mm=cfg.bga_mid_radius_mm,
                            solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                            void_fraction=0.0,
                            min_effective_fraction=cfg.min_effective_solder_fraction,
                        )
                        n_in = max(int(pg.bga_inner_count), 1)
                        n_out = max(int(pg.bga_outer_count), 0)
                        if (
                            src.theta_jc_bottom_c_per_w is not None
                            and float(src.theta_jc_bottom_c_per_w) > 0.0
                        ):
                            r_j_sub = float(src.theta_jc_bottom_c_per_w)
                        else:
                            r_j_sub = max(theta_jb - r_ball_nom / float(n_in), 0.25 * theta_jb)
                        r_spread = (
                            float(cfg.bga_substrate_r_spread_c_per_w)
                            if (
                                cfg.bga_substrate_r_spread_c_per_w is not None
                                and float(cfg.bga_substrate_r_spread_c_per_w) > 0.0
                            )
                            else max(0.5 * theta_jb, 2.0)
                        )
                        s_inner_idx = next_node
                        next_node += 1
                        extra_nodes.append(s_inner_idx)
                        internal_edges.append((j_node_idx, s_inner_idx, 1.0 / r_j_sub))
                        if inner_geom is not None:
                            rast_in = _rasterize_contact(
                                inner_geom, l_i, clip_mask, src.uniform_component_area
                            )
                            if rast_in is not None:
                                c_ids_i, c_nodes_i, c_w_i = rast_in
                                g_in = float(n_in) / r_ball
                                board_branches.append(
                                    _BoardBranchCoupling(
                                        branch_kind="bga_inner",
                                        src_node_idx=s_inner_idx,
                                        cell_ids=c_ids_i,
                                        contact_nodes=c_nodes_i,
                                        cell_weights=c_w_i,
                                        g_cells=g_in * c_w_i,
                                    )
                                )
                        if outer_geom is not None and n_out > 0:
                            rast_out = _rasterize_contact(
                                outer_geom, l_i, clip_mask, src.uniform_component_area
                            )
                            if rast_out is not None:
                                s_outer_idx = next_node
                                next_node += 1
                                extra_nodes.append(s_outer_idx)
                                internal_edges.append((s_inner_idx, s_outer_idx, 1.0 / r_spread))
                                c_ids_o, c_nodes_o, c_w_o = rast_out
                                g_out = float(n_out) / r_ball
                                board_branches.append(
                                    _BoardBranchCoupling(
                                        branch_kind="bga_outer",
                                        src_node_idx=s_outer_idx,
                                        cell_ids=c_ids_o,
                                        contact_nodes=c_nodes_o,
                                        cell_weights=c_w_o,
                                        g_cells=g_out * c_w_o,
                                    )
                                )

                    elif pkg_kind == "leaded" and pg is not None:
                        topology = "leaded"
                        n_leads = max(int(pg.lead_count), 1)
                        lead_style_use: Literal["gull_wing", "j_lead", "qfn"] = (
                            "gull_wing" if cfg.lead_style == "auto" else cfg.lead_style
                        )
                        pad_area_single = (
                            pg.lead_area_mm2 / float(n_leads) if pg.lead_area_mm2 > 0.0 else None
                        )
                        r_lead_single = (
                            float(cfg.r_lead_per_pin_c_per_w)
                            if cfg.r_lead_per_pin_c_per_w is not None
                            else compute_lead_resistance_c_per_w(
                                lead_style=lead_style_use,
                                leadframe_alloy=cfg.leadframe_alloy,
                                leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                                lead_length_mm=cfg.lead_length_mm,
                                lead_width_mm=cfg.lead_width_mm,
                                lead_thickness_mm=cfg.lead_thickness_mm,
                                pad_area_mm2=pad_area_single,
                                solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                                solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                solder_standoff_mm=cfg.solder_standoff_mm,
                                void_fraction=cfg.void_fraction,
                                min_effective_fraction=cfg.min_effective_solder_fraction,
                            )
                        )
                        r_lead_nom = (
                            float(cfg.r_lead_per_pin_c_per_w)
                            if cfg.r_lead_per_pin_c_per_w is not None
                            else compute_lead_resistance_c_per_w(
                                lead_style=lead_style_use,
                                leadframe_alloy=cfg.leadframe_alloy,
                                leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                                lead_length_mm=cfg.lead_length_mm,
                                lead_width_mm=cfg.lead_width_mm,
                                lead_thickness_mm=cfg.lead_thickness_mm,
                                pad_area_mm2=pad_area_single,
                                solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                                solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                solder_standoff_mm=cfg.solder_standoff_mm,
                                void_fraction=0.0,
                                min_effective_fraction=cfg.min_effective_solder_fraction,
                            )
                        )
                        if cfg.r_j_to_leads_internal_c_per_w is not None:
                            r_j_leads = float(cfg.r_j_to_leads_internal_c_per_w)
                        else:
                            r_j_leads = max(theta_jb - r_lead_nom / float(n_leads), 0.2 * theta_jb)
                        if r_j_leads > 0.0:
                            p_leads_idx = next_node
                            next_node += 1
                            extra_nodes.append(p_leads_idx)
                            internal_edges.append((j_node_idx, p_leads_idx, 1.0 / r_j_leads))
                        else:
                            p_leads_idx = j_node_idx

                        # Couple each lead pad individually to its actual copper island when available.
                        lead_cids_list: list[np.ndarray] = []
                        lead_cnodes_list: list[np.ndarray] = []
                        lead_g_list: list[np.ndarray] = []
                        if pg.lead_pad_wkbs:
                            g_pin = 1.0 / r_lead_single
                            for wkb in pg.lead_pad_wkbs:
                                rast_p = _rasterize_contact(
                                    shapely.from_wkb(wkb), l_i, clip_mask, src.uniform_component_area
                                )
                                if rast_p is not None:
                                    c_i, c_n, c_w = rast_p
                                    lead_cids_list.append(c_i)
                                    lead_cnodes_list.append(c_n)
                                    lead_g_list.append(g_pin * c_w)
                        elif pg.lead_wkb_hex is not None:
                            rast_l = _rasterize_contact(
                                shapely.from_wkb(pg.lead_wkb_hex),
                                l_i,
                                clip_mask,
                                src.uniform_component_area,
                            )
                            if rast_l is not None:
                                c_i, c_n, c_w = rast_l
                                lead_cids_list.append(c_i)
                                lead_cnodes_list.append(c_n)
                                lead_g_list.append((float(n_leads) / r_lead_single) * c_w)
                        if lead_g_list:
                            c_ids_l = np.concatenate(lead_cids_list)
                            c_nodes_l = np.concatenate(lead_cnodes_list)
                            g_l = np.concatenate(lead_g_list)
                            g_sum = float(np.sum(g_l))
                            board_branches.append(
                                _BoardBranchCoupling(
                                    branch_kind="leads",
                                    src_node_idx=p_leads_idx,
                                    cell_ids=c_ids_l,
                                    contact_nodes=c_nodes_l,
                                    cell_weights=g_l / g_sum if g_sum > 0.0 else g_l,
                                    g_cells=g_l,
                                )
                            )

                    else:
                        # EPAD + peripheral leads topology (keeps epad_region separate from contact_wkb_hex).
                        topology = "epad_leads"
                        if pg is not None and pg.epad_wkb_hex is not None:
                            epad_geom: Any = shapely.from_wkb(pg.epad_wkb_hex)
                            epad_area_mm2 = pg.epad_area_mm2
                        elif src.epad_region is not None:
                            epad_geom = (
                                to_polygon_geom(src.epad_region)
                                if not isinstance(src.epad_region, BaseGeometry)
                                else src.epad_region
                            )
                            epad_area_mm2 = float(epad_geom.area)
                        else:
                            epad_geom = None
                            epad_area_mm2 = 0.0

                        lead_geom: BaseGeometry | None = None
                        lead_pad_wkbs: tuple[str, ...] = ()
                        if pg is not None and pg.lead_wkb_hex is not None:
                            lead_geom = shapely.from_wkb(pg.lead_wkb_hex)
                            lead_count = max(int(pg.lead_count), 1)
                            lead_area_mm2 = pg.lead_area_mm2
                            lead_pad_wkbs = pg.lead_pad_wkbs
                        elif src.contact_wkb_hex is not None and epad_geom is not None:
                            full_contact = shapely.from_wkb(src.contact_wkb_hex)
                            diff_geom = full_contact.difference(epad_geom)
                            if diff_geom.area > 1.0e-6:
                                lead_geom = diff_geom
                                lead_area_mm2 = float(diff_geom.area)
                                lead_count = (
                                    len(diff_geom.geoms)
                                    if hasattr(diff_geom, "geoms")
                                    else 1
                                )
                            else:
                                lead_count = 0
                                lead_area_mm2 = 0.0
                        else:
                            lead_count = 0
                            lead_area_mm2 = 0.0

                        if epad_geom is not None:
                            rast_ep = _rasterize_contact(
                                epad_geom, l_i, clip_mask, src.uniform_component_area
                            )
                            if rast_ep is not None:
                                c_ids_ep, c_nodes_ep, c_w_ep = rast_ep
                                ep_area = (
                                    epad_area_mm2
                                    if epad_area_mm2 > 0.0
                                    else _geom_area_mm2(epad_geom, len(c_ids_ep))
                                )
                                r_solder_ep = compute_solder_resistance_c_per_w(
                                    ep_area,
                                    standoff_mm=cfg.solder_standoff_mm,
                                    solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                    stencil_coverage=cfg.stencil_coverage,
                                    void_fraction=cfg.void_fraction,
                                    via_wick_fraction=cfg.via_wick_fraction,
                                    min_effective_fraction=cfg.min_effective_solder_fraction,
                                )
                                r_solder_nom = compute_solder_resistance_c_per_w(
                                    ep_area,
                                    standoff_mm=cfg.solder_standoff_mm,
                                    solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                    stencil_coverage=cfg.stencil_coverage,
                                    void_fraction=0.0,
                                    via_wick_fraction=0.0,
                                    min_effective_fraction=cfg.min_effective_solder_fraction,
                                )
                                if cfg.r_epad_branch_c_per_w is not None:
                                    r_tot_ep = float(cfg.r_epad_branch_c_per_w)
                                    if r_tot_ep <= 0.0:
                                        raise ValueError("r_epad_branch_c_per_w must be positive.")
                                    # When an explicit EPAD branch resistance is given, preserve exact
                                    # series sum R_j_epad + R_solder = r_epad_branch_c_per_w at nominal
                                    # solder, while letting void/wick perturbations shift R_solder.
                                    if r_solder_nom < r_tot_ep:
                                        r_j_ep = r_tot_ep - r_solder_nom
                                        r_sol_use = r_solder_ep
                                    else:
                                        r_j_ep = 0.0
                                        r_sol_use = r_tot_ep * (r_solder_ep / r_solder_nom)
                                elif (
                                    src.theta_jc_bottom_c_per_w is not None
                                    and float(src.theta_jc_bottom_c_per_w) > 0.0
                                ):
                                    r_j_ep = float(src.theta_jc_bottom_c_per_w)
                                    r_sol_use = r_solder_ep
                                else:
                                    r_j_ep = max(theta_jb - r_solder_nom, 0.2 * theta_jb)
                                    r_sol_use = r_solder_ep

                                if r_j_ep > 0.0:
                                    p_epad_idx = next_node
                                    next_node += 1
                                    extra_nodes.append(p_epad_idx)
                                    internal_edges.append((j_node_idx, p_epad_idx, 1.0 / r_j_ep))
                                else:
                                    p_epad_idx = j_node_idx
                                g_ep_solder = 1.0 / r_sol_use
                                board_branches.append(
                                    _BoardBranchCoupling(
                                        branch_kind="epad",
                                        src_node_idx=p_epad_idx,
                                        cell_ids=c_ids_ep,
                                        contact_nodes=c_nodes_ep,
                                        cell_weights=c_w_ep,
                                        g_cells=g_ep_solder * c_w_ep,
                                    )
                                )

                        if lead_geom is not None and lead_count > 0:
                            lead_style_ep: Literal["gull_wing", "j_lead", "qfn"] = (
                                "qfn" if cfg.lead_style == "auto" else cfg.lead_style
                            )
                            pad_area_l = (
                                lead_area_mm2 / float(lead_count) if lead_area_mm2 > 0.0 else None
                            )
                            r_lead_pin = (
                                float(cfg.r_lead_per_pin_c_per_w)
                                if cfg.r_lead_per_pin_c_per_w is not None
                                else compute_lead_resistance_c_per_w(
                                    lead_style=lead_style_ep,
                                    leadframe_alloy=cfg.leadframe_alloy,
                                    leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                                    lead_length_mm=cfg.lead_length_mm,
                                    lead_width_mm=cfg.lead_width_mm,
                                    lead_thickness_mm=cfg.lead_thickness_mm,
                                    pad_area_mm2=pad_area_l,
                                    solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                                    solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                    solder_standoff_mm=cfg.solder_standoff_mm,
                                    void_fraction=cfg.void_fraction,
                                    min_effective_fraction=cfg.min_effective_solder_fraction,
                                )
                            )
                            r_j_leads_ep = (
                                float(cfg.r_j_to_leads_internal_c_per_w)
                                if cfg.r_j_to_leads_internal_c_per_w is not None
                                else max(4.0 * theta_jb, 25.0)
                            )
                            # Keep total extra internal nodes <= 3 (total <= 4 including J).
                            if r_j_leads_ep > 0.0 and len(extra_nodes) < 3:
                                p_leads_idx = next_node
                                next_node += 1
                                extra_nodes.append(p_leads_idx)
                                internal_edges.append((j_node_idx, p_leads_idx, 1.0 / r_j_leads_ep))
                                g_leads_tot = float(lead_count) / r_lead_pin
                            else:
                                p_leads_idx = j_node_idx
                                g_leads_tot = 1.0 / (
                                    r_j_leads_ep + r_lead_pin / float(lead_count)
                                )
                            lead_cids_ep: list[np.ndarray] = []
                            lead_cnodes_ep: list[np.ndarray] = []
                            lead_g_ep: list[np.ndarray] = []
                            if lead_pad_wkbs:
                                g_per_pad = g_leads_tot / float(len(lead_pad_wkbs))
                                for wkb in lead_pad_wkbs:
                                    rast_p = _rasterize_contact(
                                        shapely.from_wkb(wkb),
                                        l_i,
                                        clip_mask,
                                        src.uniform_component_area,
                                    )
                                    if rast_p is not None:
                                        c_i, c_n, c_w = rast_p
                                        lead_cids_ep.append(c_i)
                                        lead_cnodes_ep.append(c_n)
                                        lead_g_ep.append(g_per_pad * c_w)
                            else:
                                rast_l = _rasterize_contact(
                                    lead_geom, l_i, clip_mask, src.uniform_component_area
                                )
                                if rast_l is not None:
                                    c_i, c_n, c_w = rast_l
                                    lead_cids_ep.append(c_i)
                                    lead_cnodes_ep.append(c_n)
                                    lead_g_ep.append(g_leads_tot * c_w)
                            if lead_g_ep:
                                c_ids_l = np.concatenate(lead_cids_ep)
                                c_nodes_l = np.concatenate(lead_cnodes_ep)
                                g_l = np.concatenate(lead_g_ep)
                                g_sum = float(np.sum(g_l))
                                board_branches.append(
                                    _BoardBranchCoupling(
                                        branch_kind="leads",
                                        src_node_idx=p_leads_idx,
                                        cell_ids=c_ids_l,
                                        contact_nodes=c_nodes_l,
                                        cell_weights=g_l / g_sum if g_sum > 0.0 else g_l,
                                        g_cells=g_l,
                                    )
                                )

                    if not board_branches:
                        # Fallback to legacy contact if multi-node geometries did not overlap grid.
                        next_node = j_node_idx
                        use_multi_node = False
                    else:
                        all_cids = np.concatenate([b.cell_ids for b in board_branches])
                        all_cnodes = np.concatenate([b.contact_nodes for b in board_branches])
                        all_g = np.concatenate([b.g_cells for b in board_branches])
                        g_tot_all = float(np.sum(all_g))
                        all_w = all_g / g_tot_all if g_tot_all > 0.0 else np.full(len(all_cids), 1.0 / len(all_cids))
                        if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0:
                            body_area_m2 = float(src.body_area_mm2) * 1.0e-6
                        else:
                            body_mask = terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
                            n_body_cells = int(np.count_nonzero(body_mask)) or len(all_cids)
                            body_area_m2 = _infer_region_area_m2(
                                src.region, n_body_cells, cell_area_m2
                            )
                        case_len_m = math.sqrt(body_area_m2)
                        if mats.convection_orientation != "vertical":
                            case_len_m /= 4.0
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
                                cell_ids=all_cids,
                                cell_weights=all_w,
                                g_jb=1.0 / theta_jb,
                                g_cells=all_g,
                                contact_nodes=all_cnodes,
                                case_char_length_m=case_len_m,
                                network_topology=topology,
                                top_node_idx=top_node_idx,
                                internal_node_indices=tuple(extra_nodes),
                                internal_edges=tuple(internal_edges),
                                board_branches=tuple(board_branches),
                                psi_jt_spec_c_per_w=src.psi_jt_c_per_w,
                                psi_jb_spec_c_per_w=src.psi_jb_c_per_w,
                            )
                        )
                        continue

                # Legacy 2R footprint coupling (jesd51_footprint_coupling=True or simple 2R spec).
                if src.jesd51_footprint_coupling and src.contact_wkb_hex is not None:
                    contact = shapely.from_wkb(src.contact_wkb_hex)
                elif src.epad_region is not None:
                    contact = src.epad_region
                elif src.contact_wkb_hex is not None:
                    contact = shapely.from_wkb(src.contact_wkb_hex)
                else:
                    contact = src.region
                rast = _rasterize_contact(contact, l_i, clip_mask, src.uniform_component_area)
                if rast is None:
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                    )
                cell_ids, contact_nodes, cell_weights = rast
                n_cells = len(cell_ids)

                if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0:
                    body_area_m2 = float(src.body_area_mm2) * 1.0e-6
                else:
                    if src.epad_region is not None:
                        body_mask = terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
                        n_body_cells = int(np.count_nonzero(body_mask)) or n_cells
                    else:
                        n_body_cells = n_cells
                    body_area_m2 = _infer_region_area_m2(src.region, n_body_cells, cell_area_m2)

                g_jb = 1.0 / theta_jb
                g_cells = g_jb * cell_weights
                # Equivalent square package. Natural convection uses height or A/P.
                case_len_m = math.sqrt(body_area_m2)
                if mats.convection_orientation != "vertical":
                    case_len_m /= 4.0
                j_node_idx = next_node
                next_node += 1
                if isinstance(src.region, tuple) and len(src.region) == 4:
                    junction_footprints_mm[src.name] = (
                        float(src.region[0]),
                        float(src.region[1]),
                        float(src.region[2]),
                        float(src.region[3]),
                    )
                elif isinstance(src.region, BaseGeometry):
                    b0, b1, b2, b3 = src.region.bounds
                    junction_footprints_mm[src.name] = (
                        0.5 * (b0 + b2),
                        0.5 * (b1 + b3),
                        max(b2 - b0, dx_mm),
                        max(b3 - b1, dy_mm),
                    )
                else:
                    hit_r, hit_c = np.divmod(cell_ids % (ny * nx), nx)
                    x_min_h, x_max_h = float(x_arr[hit_c].min()), float(x_arr[hit_c].max())
                    y_min_h, y_max_h = float(y_arr[hit_r].min()), float(y_arr[hit_r].max())
                    junction_footprints_mm[src.name] = (
                        0.5 * (x_min_h + x_max_h),
                        0.5 * (y_min_h + y_max_h),
                        (x_max_h - x_min_h) + dx_mm,
                        (y_max_h - y_min_h) + dy_mm,
                    )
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
                        contact_nodes=contact_nodes,
                        case_char_length_m=case_len_m,
                        case_emissivity=case_emissivity,
                        package_capacitance_j_per_k=(
                            float(src.package_capacitance_j_per_k)
                            if src.package_capacitance_j_per_k is not None
                            else None
                        ),
                        solid_attached=src.name in explicitly_attached_juncs,
                        psi_jt_spec_c_per_w=src.psi_jt_c_per_w,
                        psi_jb_spec_c_per_w=src.psi_jb_c_per_w,
                        package_family=src.package_family,
                    )
                )
            else:
                contact = src.epad_region if src.epad_region is not None else src.region
                if src.contact_wkb_hex is not None:
                    contact = shapely.from_wkb(src.contact_wkb_hex)
                rast = _rasterize_contact(contact, l_i, clip_mask, src.uniform_component_area)
                if rast is None:
                    raise ValueError(
                        f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                    )
                cell_ids, contact_nodes, cell_weights = rast
                np.add.at(device_power_map_w.ravel(), cell_ids, float(src.power_w) * cell_weights)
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
                        cell_ids=cell_ids,
                        contact_nodes=contact_nodes,
                        cell_weights=cell_weights,
                    )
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

        solid_3d_warnings_list: list[str] = []
        if effective_3d_specs:
            ingested_meshes, _fallback_refs, solid_3d_warnings_list = ingest_solid_3d_groups(
                effective_3d_specs,
                layer_names=layer_names,
                layer_z_mm=layer_z_mm,
                board_surface_3d=board_surface_3d,
                contact_tol_mm=contact_tol_mm,
                max_voxels_per_solid=max_voxels_per_solid,
                max_total_voxels=max_total_voxels,
            )
            solid_meshes_list.extend(ingested_meshes)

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

        # Assemble all 3D voxel solids (parametric/explicit ThermalSolid3DSpec and
        # ingested STEP/OBJ Solid3DThermalSpec clusters) into the same global CSR graph.
        solid_ext_nodes_parts: list[np.ndarray] = []
        solid_ext_area_parts: list[np.ndarray] = []
        solid_ext_orient_parts: list[np.ndarray] = []
        solid_ext_rhalf_parts: list[np.ndarray] = []
        solid_ext_eps_parts: list[np.ndarray] = []
        solid_ext_hov_parts: list[np.ndarray] = []
        solid_ext_sidx_parts: list[np.ndarray] = []
        solid_ext_gidx_parts: list[np.ndarray] = []

        solid_fix_nodes_parts: list[np.ndarray] = []
        solid_fix_g_parts: list[np.ndarray] = []
        solid_fix_t_parts: list[np.ndarray] = []
        solid_fix_sidx_parts: list[np.ndarray] = []

        solid_patch_rhs_w: np.ndarray | None = None
        solid_heat_cap_j_per_k: np.ndarray | None = None
        junction_solid_branches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        solid_group_contacts: dict[
            tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]
        ] = {}
        solid_top_covered_m2 = np.zeros((ny, nx), dtype=np.float64)
        solid_bot_covered_m2 = np.zeros((ny, nx), dtype=np.float64)

        if solid_meshes_list:
            solid_patch_rhs_w = np.zeros(n_total, dtype=np.float64)
            solid_heat_cap_j_per_k = np.zeros(n_total, dtype=np.float64)
            meshes_by_name: dict[str, tuple[VoxelSolidMesh, int]] = {}
            per_solid_contact_masks: list[tuple[np.ndarray, np.ndarray]] = []
            for s_idx, (mesh_s, s_off) in enumerate(
                zip(solid_meshes_list, solid_node_offsets_list, strict=True)
            ):
                meshes_by_name[mesh_s.name] = (mesh_s, s_off)
                if mesh_s.edge_u.size:
                    edge_u_parts.append(mesh_s.edge_u.astype(np.int64) + s_off)
                    edge_v_parts.append(mesh_s.edge_v.astype(np.int64) + s_off)
                    edge_g_parts.append(mesh_s.edge_g)
                solid_patch_rhs_w[s_off : s_off + mesh_s.n_cells] = mesh_s.patch_rhs_w
                solid_heat_cap_j_per_k[s_off : s_off + mesh_s.n_cells] = (
                    mesh_s.rho_cp_j_per_m3k * mesh_s.volumes_m3
                )

                # Couple 3D solid to 2.5D PCB layer cells and cut-cell foil islands.
                grp_contact_raw: dict[int, dict[str, Any]] | None = (
                    {} if mesh_s.group_records else None
                )
                cu_pcb, cv_pcb, cg_pcb, cov_m2, tgt_li, pcb_contact_mask = (
                    build_solid_pcb_couplings(
                        mesh_s,
                        s_off,
                        layer_names=layer_names,
                        layer_z_mm=layer_z_mm,
                        x_coords_mm=x_arr,
                        y_coords_mm=y_arr,
                        dx_mm=dx_mm,
                        dy_mm=dy_mm,
                        node_id_grid=node_id,
                        board_area_fraction=a_board,
                        foil=foil,
                        fragment_start=fragment_start,
                        board_surface_3d=board_surface_3d,
                        group_contact_out=grp_contact_raw,
                    )
                )
                if cu_pcb.size:
                    edge_u_parts.append(cu_pcb.astype(np.int64))
                    edge_v_parts.append(cv_pcb.astype(np.int64))
                    edge_g_parts.append(cg_pcb)
                    if tgt_li == 0:
                        solid_top_covered_m2 += cov_m2
                    elif tgt_li == n_layers - 1:
                        solid_bot_covered_m2 += cov_m2
                if grp_contact_raw:
                    for grp_i, gc in grp_contact_raw.items():
                        solid_group_contacts[(s_idx, grp_i)] = (
                            np.asarray(gc["vox"], dtype=np.int32),
                            np.asarray(gc["pcb"], dtype=np.int32),
                            np.asarray(gc["g"], dtype=np.float64),
                            np.asarray(gc["area"], dtype=np.float64),
                            str(gc["layer"]),
                        )

                # Couple 3D solid to attached 2R junction nodes (e.g. shared or parametric heatsink).
                cu_j, cv_j, cg_j, j_branches, j_contact_mask = build_solid_junction_couplings(
                    mesh_s,
                    s_off,
                    junction_specs=junction_specs,
                    junction_footprints_mm=junction_footprints_mm,
                )
                if cu_j.size:
                    edge_u_parts.append(cu_j.astype(np.int64))
                    edge_v_parts.append(cv_j.astype(np.int64))
                    edge_g_parts.append(cg_j)
                    for j_nid, (sn_arr, sg_arr) in j_branches.items():
                        if j_nid in junction_solid_branches:
                            prev_n, prev_g = junction_solid_branches[j_nid]
                            junction_solid_branches[j_nid] = (
                                np.concatenate((prev_n, sn_arr)),
                                np.concatenate((prev_g, sg_arr)),
                            )
                        else:
                            junction_solid_branches[j_nid] = (sn_arr, sg_arr)

                per_solid_contact_masks.append((pcb_contact_mask, j_contact_mask))

                if mesh_s.fixed_cell_ids.size:
                    solid_fix_nodes_parts.append(
                        mesh_s.fixed_cell_ids.astype(np.int32) + s_off
                    )
                    solid_fix_g_parts.append(mesh_s.fixed_g_w_per_k)
                    solid_fix_t_parts.append(mesh_s.fixed_temp_c)
                    solid_fix_sidx_parts.append(
                        np.full(mesh_s.fixed_cell_ids.size, s_idx, dtype=np.int32)
                    )

            solid_gap_masks: dict[str, np.ndarray] = {}
            if air_gaps:
                (
                    gu_ag,
                    gv_ag,
                    gg_ag,
                    solid_gap_masks,
                    board_top_gap_cov,
                    board_bot_gap_cov,
                ) = build_air_gap_couplings(
                    air_gaps,
                    meshes_by_name,
                    ambient_temp_c=float(ambient_temp_c),
                    layer_names=layer_names,
                    layer_z_mm=layer_z_mm,
                    x_coords_mm=x_arr,
                    y_coords_mm=y_arr,
                    dx_mm=dx_mm,
                    dy_mm=dy_mm,
                    node_id_grid=node_id,
                    board_area_fraction=a_board,
                    board_surface_3d=board_surface_3d,
                    return_masks=True,
                )
                if gu_ag.size:
                    edge_u_parts.append(gu_ag.astype(np.int64))
                    edge_v_parts.append(gv_ag.astype(np.int64))
                    edge_g_parts.append(gg_ag)
                if board_top_gap_cov is not None:
                    solid_top_covered_m2 += board_top_gap_cov
                if board_bot_gap_cov is not None:
                    solid_bot_covered_m2 += board_bot_gap_cov

            # Mask all contact and air-gap-facing exterior faces before ambient convection/radiation.
            for s_idx, (mesh_s, s_off) in enumerate(
                zip(solid_meshes_list, solid_node_offsets_list, strict=True)
            ):
                pcb_contact_mask, j_contact_mask = per_solid_contact_masks[s_idx]
                gap_mask = solid_gap_masks.get(mesh_s.name)
                keep_ext = ~(pcb_contact_mask | j_contact_mask)
                if gap_mask is not None and gap_mask.size == keep_ext.size:
                    keep_ext = keep_ext & (~gap_mask)
                if np.any(keep_ext):
                    n_keep = int(np.count_nonzero(keep_ext))
                    solid_ext_nodes_parts.append(
                        mesh_s.ext_cell_ids[keep_ext].astype(np.int32) + s_off
                    )
                    solid_ext_area_parts.append(mesh_s.ext_area_m2[keep_ext])
                    solid_ext_orient_parts.append(mesh_s.ext_orient[keep_ext])
                    solid_ext_rhalf_parts.append(mesh_s.ext_r_half_m2k_per_w[keep_ext])
                    solid_ext_eps_parts.append(mesh_s.ext_emissivity[keep_ext])
                    solid_ext_hov_parts.append(mesh_s.ext_h_override[keep_ext])
                    solid_ext_sidx_parts.append(np.full(n_keep, s_idx, dtype=np.int32))
                    if mesh_s.ext_group_idx is not None:
                        solid_ext_gidx_parts.append(
                            mesh_s.ext_group_idx[keep_ext].astype(np.int32)
                        )
                    else:
                        solid_ext_gidx_parts.append(np.full(n_keep, -1, dtype=np.int32))
                if mesh_s.group_records and mesh_s.ext_group_idx is not None:
                    for g_i, rec in enumerate(mesh_s.group_records):
                        g_ext_mask = keep_ext & (mesh_s.ext_group_idx == g_i)
                        rec.exterior_area_mm2 = (
                            float(np.sum(mesh_s.ext_area_m2[g_ext_mask])) * 1.0e6
                            if np.any(g_ext_mask)
                            else 0.0
                        )

        board_sink_diag: np.ndarray | None = None
        board_sink_rhs: np.ndarray | None = None
        if board_sinks:
            board_sink_diag = np.zeros(n_total, dtype=np.float64)
            has_sink_offset = False
            sink_rhs_buf = np.zeros(n_total, dtype=np.float64)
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
                d_sink = (
                    float(sink.sink_temp_c) - float(ambient_temp_c)
                    if sink.sink_temp_c is not None
                    else 0.0
                )
                if d_sink != 0.0:
                    has_sink_offset = True
                if sink.layer is None:
                    share = g_sink / float(n_layers)
                    for l_s in range(n_layers):
                        g_add = share * sw
                        np.add.at(board_sink_diag, node_id[l_s, sr, sc], g_add)
                        if d_sink != 0.0:
                            np.add.at(sink_rhs_buf, node_id[l_s, sr, sc], g_add * d_sink)
                else:
                    g_add = g_sink * sw
                    np.add.at(board_sink_diag, node_id[layer_idx[sink.layer], sr, sc], g_add)
                    if d_sink != 0.0:
                        np.add.at(sink_rhs_buf, node_id[layer_idx[sink.layer], sr, sc], g_add * d_sink)
            if has_sink_offset:
                board_sink_rhs = sink_rhs_buf

        base_surf_m2 = (
            a_board * cell_area_m2
            if a_board is not None
            else np.full((ny, nx), cell_area_m2, dtype=np.float64)
        )
        top_prim_area_m2 = base_surf_m2.copy()
        bot_prim_area_m2 = base_surf_m2.copy()
        sec_top_nodes: np.ndarray | None = None
        sec_top_cells: np.ndarray | None = None
        sec_top_area_m2: np.ndarray | None = None
        if 0 in sec_frac_by_layer:
            g0 = foil[0]
            sec_top_cells = g0.secondary_cells.astype(np.int64)
            sec_top_nodes = np.arange(
                fragment_start[0], fragment_start[0] + len(sec_top_cells), dtype=np.int64
            )
            sec_top_area_m2 = sec_frac_by_layer[0] * cell_area_m2
            sub_top = np.bincount(
                sec_top_cells, weights=sec_top_area_m2, minlength=ny * nx
            ).reshape((ny, nx))
            top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - sub_top)

        sec_bot_nodes: np.ndarray | None = None
        sec_bot_cells: np.ndarray | None = None
        sec_bot_area_m2: np.ndarray | None = None
        bot_li = n_layers - 1
        if bot_li in sec_frac_by_layer:
            gb_last = foil[bot_li]
            sec_bot_cells = gb_last.secondary_cells.astype(np.int64)
            sec_bot_nodes = np.arange(
                fragment_start[bot_li], fragment_start[bot_li] + len(sec_bot_cells), dtype=np.int64
            )
            sec_bot_area_m2 = sec_frac_by_layer[bot_li] * cell_area_m2
            sub_bot = np.bincount(
                sec_bot_cells, weights=sec_bot_area_m2, minlength=ny * nx
            ).reshape((ny, nx))
            bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - sub_bot)

        if solid_meshes_list:
            top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - solid_top_covered_m2)
            bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - solid_bot_covered_m2)

        chassis_diag: np.ndarray | None = None
        chassis_rhs: np.ndarray | None = None
        if chassis_contacts:
            chassis_diag = np.zeros(n_total, dtype=np.float64)
            chassis_rhs_buf = np.zeros(n_total, dtype=np.float64)
            has_chassis_offset = False
            for contact in chassis_contacts:
                if contact.layers is not None:
                    unknown = [ln for ln in contact.layers if ln not in layer_idx]
                    if unknown:
                        raise ValueError(
                            f"Chassis contact {contact.name!r} references unknown layers: {unknown!r}."
                        )
                    if not contact.layers:
                        raise ValueError(f"Chassis contact {contact.name!r} layers cannot be empty.")
                    target_layers = tuple(layer_idx[ln] for ln in contact.layers)
                elif contact.layer is not None:
                    if contact.layer not in layer_idx:
                        raise ValueError(
                            f"Chassis contact {contact.name!r} references unknown layer {contact.layer!r}."
                        )
                    target_layers = (layer_idx[contact.layer],)
                else:
                    target_layers = tuple(range(n_layers))

                geom = _coerce_contact_region(contact.region)
                area_mm2 = _region_overlap_areas_mm2(
                    geom, x_arr, y_arr, dx_mm, dy_mm, a_board
                )
                covered_m2 = area_mm2 * 1.0e-6
                if contact.r_tim_m2k_per_w is not None:
                    h_contact = 1.0 / float(contact.r_tim_m2k_per_w)
                    g_cell_grid = h_contact * covered_m2
                else:
                    g_lumped = float(contact.conductance_w_per_k)  # type: ignore[arg-type]
                    w_c = _region_overlap_weights(geom, x_arr, y_arr, dx_mm, dy_mm, a_board)
                    g_cell_grid = g_lumped * w_c

                cr, cc = np.nonzero(g_cell_grid > 0.0)
                if len(cr) == 0:
                    continue
                if 0 in target_layers:
                    top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - covered_m2)
                if bot_li in target_layers:
                    bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - covered_m2)
                g_cells_total = g_cell_grid[cr, cc] / float(len(target_layers))
                d_chassis = float(contact.sink_temp_c) - float(ambient_temp_c)
                if d_chassis != 0.0:
                    has_chassis_offset = True

                for li in target_layers:
                    if li in sec_frac_by_layer and li in foil:
                        g_foil = foil[li]
                        s_cells = g_foil.secondary_cells.astype(np.int64)
                        s_nodes = np.arange(
                            fragment_start[li], fragment_start[li] + len(s_cells), dtype=np.int64
                        )
                        cell_flat = cr * nx + cc
                        g_flat = np.zeros(ny * nx, dtype=np.float64)
                        g_flat[cell_flat] = g_cells_total
                        base_a = base_surf_m2.ravel()
                        s_frac = np.divide(
                            sec_frac_by_layer[li] * cell_area_m2,
                            np.maximum(base_a[s_cells], 1.0e-30),
                        )
                        s_frac = np.clip(s_frac, 0.0, 1.0)
                        g_sec = g_flat[s_cells] * s_frac
                        sec_sum = np.bincount(s_cells, weights=g_sec, minlength=ny * nx)
                        g_prim = np.maximum(0.0, g_flat - sec_sum)[cell_flat]
                        np.add.at(chassis_diag, node_id[li, cr, cc], g_prim)
                        np.add.at(chassis_diag, s_nodes, g_sec)
                        if d_chassis != 0.0:
                            np.add.at(chassis_rhs_buf, node_id[li, cr, cc], g_prim * d_chassis)
                            np.add.at(chassis_rhs_buf, s_nodes, g_sec * d_chassis)
                    else:
                        np.add.at(chassis_diag, node_id[li, cr, cc], g_cells_total)
                        if d_chassis != 0.0:
                            np.add.at(
                                chassis_rhs_buf, node_id[li, cr, cc], g_cells_total * d_chassis
                            )
            if has_chassis_offset:
                chassis_rhs = chassis_rhs_buf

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
            solid_ext_group_idx=(
                np.concatenate(solid_ext_gidx_parts)
                if solid_ext_gidx_parts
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
            solid_group_contacts=solid_group_contacts,
            solid_3d_warnings=tuple(solid_3d_warnings_list),
        )

        model._foil_parts = {
            i: (g.secondary_cells, g.secondary_parts, g.primary_parts, fragment_start[i])
            for i, g in foil.items() if len(g.secondary_cells)
        }
        return model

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

    @_model_transaction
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
        """Solve steady-state (or single Backward-Euler step) temperature field."""
        n_junc = len(self.junction_specs)
        patch_scale = float(_power_scale)
        if _port_power_w is not None:
            port_p = np.asarray(_port_power_w, dtype=np.float64).ravel()
            if port_p.shape != (len(self.port_refs),):
                raise ValueError(
                    f"_port_power_w shape {port_p.shape} != {(len(self.port_refs),)}."
                )
            if not np.all(np.isfinite(port_p)) or np.any(port_p < 0.0):
                raise ValueError("_port_power_w must contain non-negative finite values.")
            power_map_w = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.float64)
            power_map_flat = power_map_w.ravel()
            for s_idx, surf in enumerate(self.surface_specs):
                np.add.at(power_map_flat, surf.cell_ids, float(port_p[n_junc + s_idx]) * surf.cell_weights)
        else:
            port_p = patch_scale * self.port_power_w
            power_map_w = self.device_power_map_w * patch_scale
        if joule_power_map_w is not None:
            j_map = np.asarray(joule_power_map_w, dtype=np.float64)
            if j_map.shape != (self.n_layers, self.ny, self.nx):
                raise ValueError(
                    f"joule_power_map_w shape {j_map.shape} does not match grid "
                    f"{(self.n_layers, self.ny, self.nx)}."
                )
            power_map_w = power_map_w + j_map

        rhs = self.heat_injection @ port_p
        if joule_power_map_w is not None:
            rhs[:self.n_grid] += j_map.ravel()
            if _fragment_w is not None:
                # The public raster still contains all losses. This is a transfer
                # from each primary RHS row, not an additional source.
                flat = self.sec_all_layers * (self.ny*self.nx) + self.sec_all_cells
                np.subtract.at(rhs, flat, _fragment_w)
                rhs[self.sec_all_nodes] += _fragment_w
        if self.solid_patch_rhs_w is not None:
            rhs = rhs + patch_scale * self.solid_patch_rhs_w
        solid_patch_power_w = (
            float(np.sum(patch_scale * self.solid_patch_rhs_w))
            if self.solid_patch_rhs_w is not None
            else 0.0
        )
        n_surf = len(self.surface_specs)
        solid_group_power_w = float(np.sum(port_p[n_junc + n_surf :]))
        total_power_w = (
            float(np.sum(power_map_w))
            + sum(float(rhs[junc.node_idx]) for junc in self.junction_specs)
            + solid_patch_power_w
            + solid_group_power_w
        )

        if self.solid_fixed_nodes.size:
            np.add.at(
                rhs,
                self.solid_fixed_nodes,
                self.solid_fixed_g * (self.solid_fixed_temp_c - self.ambient_temp_c),
            )

        if _cap_over_dt is not None and _prev_delta_t is not None:
            rhs = rhs + _cap_over_dt * _prev_delta_t

        if _initial_delta_t_full is not None and len(_initial_delta_t_full) == self.n_total:
            delta_t_flat = np.asarray(_initial_delta_t_full, dtype=np.float64).copy()
            temp_c = self.ambient_temp_c + delta_t_flat[: self.n_grid].reshape(
                (self.n_layers, self.ny, self.nx)
            )
        else:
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
            delta_t_flat = np.zeros(self.n_total, dtype=np.float64)
            delta_t_flat[: self.n_grid] = (temp_c - self.ambient_temp_c).ravel()
            if len(self.sec_all_nodes):
                delta_t_flat[self.sec_all_nodes] = (
                    temp_c.reshape(self.n_layers, -1)[self.sec_all_layers, self.sec_all_cells]
                    - self.ambient_temp_c
                )

        mats = self.materials
        if rad_max_iter < 1:
            raise ValueError("rad_max_iter must be positive.")
        n_rad_loops = rad_max_iter if mats.include_radiation else 1
        clamp_ids, fixed, free, target, reduced_csr_template = self._get_edge_clamp_structures()
        temp_dep_conv = bool(mats.use_temp_dependent_convection) or (
            mats.small_board_convection
            and mats.airflow_m_per_s == 0.0
            and mats.forced_h_conv_top_override_w_per_m2k is None
            and mats.forced_h_conv_bottom_override_w_per_m2k is None
        )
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
            if mats.convection_char_length_m is not None and mats.airflow_m_per_s is None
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
        board_conv_options: dict[str, float] = {"ambient_temp_c": self.ambient_temp_c}
        if small_pcb_conv and top_orient != "vertical":
            width_mm, height_mm = self.nx * self.dx_mm, self.ny * self.dy_mm
            if self.board_area_fraction is not None:
                # Exclude grid padding. For axis-aligned rectangles retain fractional
                # edge cells. For irregular boards use the occupied grid envelope.
                frac = self.board_area_fraction
                xs = np.flatnonzero(np.any(frac > 0.0, axis=0))
                ys = np.flatnonzero(np.any(frac > 0.0, axis=1))
                if xs.size and ys.size:
                    box = frac[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1]
                    width_mm, height_mm = box.shape[1] * self.dx_mm, box.shape[0] * self.dy_mm
                    if np.all(box > 0.0) and box.max() == 1.0:
                        width_mm = float(box.max(axis=0).sum()) * self.dx_mm
                        height_mm = float(box.max(axis=1).sum()) * self.dy_mm
            board_conv_options["half_short_side_m"] = 0.5 * mm_to_m(min(width_mm, height_mm))
        self.half_short_side_m = board_conv_options.get("half_short_side_m")
        forced_flow_len_m: float | None = None
        if small_pcb_conv and mats.airflow_m_per_s is not None and mats.airflow_m_per_s > 0.0:
            # With no prescribed flow direction assume parallel flow along x
            # on horizontal boards, along the height on vertical boards.
            flow_len_m = mats.convection_char_length_m
            if flow_len_m is None:
                flow_len_m = mm_to_m(
                    self.ny * self.dy_mm if top_orient == "vertical" else self.nx * self.dx_mm
                )
            pcb_forced_convection_h(
                mats.airflow_m_per_s, flow_len_m, ambient_temp_c=self.ambient_temp_c
            )
            forced_flow_len_m = flow_len_m
        has_forced_mode = (not temp_dep_conv) and (
            mats.airflow_m_per_s is not None
            or mats.forced_h_conv_top_override_w_per_m2k is not None
            or mats.forced_h_conv_bottom_override_w_per_m2k is not None
        )
        has_airflow = forced_flow_len_m is not None or not small_pcb_conv
        top_is_forced = has_forced_mode and (
            mats.forced_h_conv_top_override_w_per_m2k is not None
            or (has_airflow and mats.airflow_side in {"both", "top"})
        )
        bot_is_forced = has_forced_mode and (
            mats.forced_h_conv_bottom_override_w_per_m2k is not None
            or (has_airflow and mats.airflow_side in {"both", "bottom"})
        )
        single_sided_forced = has_forced_mode and (not top_is_forced or not bot_is_forced)
        if temp_dep_conv or single_sided_forced or forced_flow_len_m is not None:
            n_rad_loops = max(rad_max_iter, 30)
        elif n_junc > 0:
            n_rad_loops = max(n_rad_loops, 3)

        surf_area_m2: np.ndarray | float = (
            self.board_area_fraction * self.cell_area_m2
            if self.board_area_fraction is not None
            else self.cell_area_m2
        )
        top_prim_area = (
            self.top_prim_area_m2 if self.top_prim_area_m2 is not None else surf_area_m2
        )
        bot_prim_area = (
            self.bot_prim_area_m2 if self.bot_prim_area_m2 is not None else surf_area_m2
        )
        t_board_m = mm_to_m(self.default_board_thickness_mm)
        if self.edge_perimeter_m is not None and not (math.isfinite(t_board_m) and t_board_m > 0):
            raise ValueError("Exposed edge area requires positive finite board thickness.")
        edge_area_m2: np.ndarray | None = (
            self.edge_perimeter_m * t_board_m if self.edge_perimeter_m is not None else None
        )
        r_sub_1l = t_board_m / self.k_diel_z_bot if self.n_layers == 1 else 0.0
        def _eval_face_h_conv(
            t_face_c: np.ndarray, is_top: bool
        ) -> np.ndarray | float:
            orient = top_orient if is_top else bot_orient
            if temp_dep_conv:
                return conv_fn(
                    t_face_c - self.ambient_temp_c,
                    conv_len_m,
                    orient,
                    **board_conv_options,
                )
            if has_forced_mode:
                ov = (
                    mats.forced_h_conv_top_override_w_per_m2k
                    if is_top
                    else mats.forced_h_conv_bottom_override_w_per_m2k
                )
                is_f = top_is_forced if is_top else bot_is_forced
                base_h = (
                    mats.h_conv_top_w_per_m2k if is_top else mats.h_conv_bottom_w_per_m2k
                )
                if ov is not None:
                    return float(ov)
                if is_f:
                    if forced_flow_len_m is not None:
                        rise = t_face_c - self.ambient_temp_c
                        h_nat = conv_fn(
                            rise,
                            conv_len_m,
                            orient,
                            **board_conv_options,
                        )
                        h_forced = pcb_forced_convection_h(
                            mats.airflow_m_per_s or 0.0,
                            forced_flow_len_m,
                            ambient_temp_c=self.ambient_temp_c,
                            temp_rise_c=rise,
                        )
                        return _blend_mixed_convection_h(h_forced, h_nat)
                    return base_h
                return conv_fn(
                    t_face_c - self.ambient_temp_c,
                    conv_len_m,
                    orient,
                    **board_conv_options,
                )
            return mats.h_conv_top_w_per_m2k if is_top else mats.h_conv_bottom_w_per_m2k

        solver_used = "spsolve"
        residual_norm = 0.0
        rad_iters = 0
        nonlinear_bc = (
            mats.include_radiation
            or temp_dep_conv
            or single_sided_forced
            or forced_flow_len_m is not None
        )
        warm_started = bool(np.any(delta_t_flat))
        projected = _refinement and warm_started and self.n_total > 125_000
        large_steady = self.n_total >= 200_000 and _cap_over_dt is None
        amb = self.ambient_temp_c
        ta = amb + CELSIUS_TO_KELVIN
        t_rad_c = (
            float(mats.radiation_sink_temp_c)
            if mats.radiation_sink_temp_c is not None
            else amb
        )
        t_rad_k = t_rad_c + CELSIUS_TO_KELVIN
        d_rad = t_rad_c - amb

        # Pre-solve singularity guard for steady-state solves: every active board
        # island must have at least one active heat-removal path.
        if _cap_over_dt is None:
            has_rad_path = bool(mats.include_radiation and mats.emissivity > 0.0)
            has_conv_path = bool(
                temp_dep_conv
                or (
                    has_forced_mode
                    and (
                        (mats.forced_h_conv_top_override_w_per_m2k or 0.0) > 0.0
                        or (mats.forced_h_conv_bottom_override_w_per_m2k or 0.0) > 0.0
                        or (mats.airflow_m_per_s or 0.0) > 0.0
                        or not top_is_forced
                        or not bot_is_forced
                    )
                )
                or (not has_forced_mode and (mats.h_conv_top_w_per_m2k > 0.0 or mats.h_conv_bottom_w_per_m2k > 0.0))
            )
            if not has_rad_path and not has_conv_path:
                has_sink = fixed.copy()
                if self.board_sink_diag is not None:
                    has_sink |= self.board_sink_diag > 0.0
                if self.chassis_diag is not None:
                    has_sink |= self.chassis_diag > 0.0
                if self.solid_fixed_nodes.size:
                    has_sink[self.solid_fixed_nodes] = True
                for junc in self.junction_specs:
                    if (
                        junc.heatsink_rth_c_per_w is not None
                        and ((junc.theta_jc_c_per_w or 0.0) + junc.heatsink_rth_c_per_w) > 0.0
                    ):
                        has_sink[junc.node_idx] = True
                if not np.any(has_sink):
                    raise ValueError(
                        "Singular thermal problem: zero convection and radiation is disabled "
                        "(or emissivity=0), with no edge clamps, chassis contacts, or conductive sinks."
                    )
                nz = np.abs(self.off_vals) > 0.0
                adj = csr_matrix(
                    (
                        np.ones(int(np.count_nonzero(nz)), dtype=np.int8),
                        (self.off_rows[nz], self.off_cols[nz]),
                    ),
                    shape=(self.n_total, self.n_total),
                )
                n_comp, labels = _connected_components(adj, directed=False)
                active_nodes = np.ones(self.n_total, dtype=bool)
                if self.board_area_fraction is not None:
                    pad_mask = np.tile((self.board_area_fraction <= 0.0).ravel(), self.n_layers)
                    active_nodes[: self.n_grid] = ~pad_mask
                active_labels = np.unique(labels[active_nodes])
                sink_labels = set(np.unique(labels[has_sink]).tolist())
                for comp_id in active_labels:
                    if int(comp_id) not in sink_labels:
                        raise ValueError(
                            "Singular thermal problem: thermally isolated board island has no "
                            "active heat-removal path (zero convection, radiation disabled, and "
                            "no edge clamp or conductive sink on that island)."
                        )


        def film(rise, area, r_area, hc_fn, emissivity: float | None = None):
            """Return physical flux and tangent at the outer surface of a series resistance.

            Solve u = s + R q(s) locally (copper rise u, exposed surface rise s).
            q_r is the exact fourth-power difference to T_rad; its derivative is 4 eps sigma T^3.
            Natural-convection h is frozen only in the global Jacobian, not in q.
            """
            eff_eps_sig = (
                (mats.emissivity if emissivity is None else emissivity) * STEFAN_BOLTZMANN
                if mats.include_radiation
                else 0.0
            )
            surf = np.asarray(rise, dtype=float)
            if r_area:
                lo = np.minimum(np.minimum(0.0, d_rad), surf)
                hi = np.maximum(np.maximum(0.0, d_rad), surf)
            for _ in range(60):
                hc = hc_fn(surf + amb)
                ts = ta + surf
                hr = eff_eps_sig * (ts + t_rad_k) * (ts * ts + t_rad_k * t_rad_k)
                slope = hc + 4 * eff_eps_sig * ts**3
                if not r_area:
                    break
                err = surf + r_area * (hc * surf + hr * (surf - d_rad)) - rise
                ok = abs(err) <= 2e-12 * (1 + abs(rise) + abs(d_rad))
                if np.all(ok):
                    break
                lo = np.where(err < 0, surf, lo)
                hi = np.where(err > 0, surf, hi)
                step = surf - err / (1 + r_area * slope)
                surf = np.where(ok, surf, np.where((step >= lo) & (step <= hi), step, .5*(lo+hi)))
            else:
                raise RuntimeError("Surface film balance did not converge")
            sec = (hc + hr) / (1 + r_area * (hc + hr))
            tan = slope / (1 + r_area * slope)
            q_conv = hc * surf * area
            q_rad = hr * (surf - d_rad) * area
            q_out = q_conv + q_rad
            return sec, tan, q_out, q_rad, q_conv, hc

        def boundary(rises):
            # q_b equals the physical outgoing watts at u, including coatings and affine T_rad.
            sec = np.zeros_like(rises)
            jac = np.zeros_like(rises)
            q_b = np.zeros_like(rises)
            grid = rises[:self.n_grid].reshape(temp_c.shape)
            face_conv_w = rad_w = edge_w = 0.
            h_face = []
            foot = []
            for i, (ids, area, res, ext, ea) in enumerate((
                (self.top_ids, top_prim_area, mats.coating_top_m2k_per_w,
                 self.sec_top_nodes, self.sec_top_area_m2),
                (self.bot_ids, bot_prim_area, mats.coating_bottom_m2k_per_w+r_sub_1l,
                 self.sec_bot_nodes, self.sec_bot_area_m2),
            )):
                def hc(t, top=i == 0):
                    return _eval_face_h_conv(t, top)
                for is_main, group, aa in ((True, ids, area), (False, ext, ea)):
                    if not len(group):
                        continue
                    u = grid[0 if i == 0 else -1] if is_main else rises[group]
                    ks, kt, q_out, qr, qc, h = film(u, aa, res, hc)
                    sec[group] += np.broadcast_to(ks*aa, u.shape).ravel()
                    jac[group] += np.broadcast_to(kt*aa, u.shape).ravel()
                    q_b[group] += np.broadcast_to(q_out, u.shape).ravel()
                    face_conv_w += float(np.sum(qc))
                    rad_w += float(np.sum(qr))
                    if is_main:
                        h_face.append(h)
                        foot.append(ks)

            if edge_area_m2 is not None:
                if temp_dep_conv and not (small_pcb_conv and top_orient != "vertical"):
                    def edge_h(t):
                        return conv_fn(t-amb, conv_len_m if top_orient == "vertical" else t_board_m,
                                       "vertical", ambient_temp_c=amb)
                else:
                    def edge_h(t):
                        return 0.5 * (h_face[0] + h_face[1])
                # Each boundary half-cell exchanges heat at its own temperature.
                for layer, ids in ((0, self.top_ids), (-1, self.bot_ids)):
                    u = grid[layer]
                    area = .5 * edge_area_m2
                    ks, kt, q_out, _, _, _ = film(u, area, 0., edge_h)
                    sec[ids] += (ks * area).ravel()
                    jac[ids] += (kt * area).ravel()
                    q_b[ids] += q_out.ravel()
                    edge_w += float(np.sum(q_out))

            packages = np.zeros(n_junc)
            pkg_heat = np.zeros(n_junc)
            for k, junc in enumerate(self.junction_specs):
                has_ctop = junc.top_node_idx is not None
                idx = junc.top_node_idx if has_ctop else junc.node_idx
                if junc.solid_attached:
                    packages[k] = 0.0
                    continue
                theta = junc.theta_jc_c_per_w
                if junc.heatsink_rth_c_per_w is not None:
                    res = (
                        junc.heatsink_rth_c_per_w
                        if has_ctop
                        else ((theta or 0.) + junc.heatsink_rth_c_per_w)
                    )
                    gs = gt = 1. / res if res > 0 else 0.
                    q_pkg = gs * rises[idx]
                elif theta is not None and junc.body_area_m2 > 0.:
                    bot = self.n_layers > 1 and junc.layer_idx == self.n_layers - 1
                    orient = bot_orient if bot else top_orient
                    length = junc.case_char_length_m if small_pcb_conv else conv_len_m
                    override = (mats.forced_h_conv_bottom_override_w_per_m2k if bot else
                                mats.forced_h_conv_top_override_w_per_m2k)
                    forced = bot_is_forced if bot else top_is_forced

                    def case_h(t, *, override=override, forced=forced, length=length,
                               orient=orient, bot=bot, area=junc.body_area_m2):
                        if override is not None:
                            return override
                        if (
                            temp_dep_conv
                            or (has_forced_mode and not forced)
                            or forced_flow_len_m is not None
                        ):
                            rise = t - amb
                            natural = conv_fn(rise, length, orient, ambient_temp_c=amb)
                            if forced and forced_flow_len_m is not None:
                                h_forced = pcb_forced_convection_h(
                                    mats.airflow_m_per_s or 0.0,
                                    math.sqrt(area),
                                    ambient_temp_c=amb,
                                    temp_rise_c=rise,
                                )
                                return _blend_mixed_convection_h(h_forced, natural)
                            return natural
                        return mats.h_conv_bottom_w_per_m2k if bot else mats.h_conv_top_w_per_m2k

                    r_film_area = 0.0 if has_ctop else (theta * junc.body_area_m2)
                    ks, kt, q_out, _, _, _ = film(
                        rises[idx],
                        junc.body_area_m2,
                        r_film_area,
                        case_h,
                        emissivity=junc.case_emissivity,
                    )
                    gs = float(ks) * junc.body_area_m2
                    gt = float(kt) * junc.body_area_m2
                    q_pkg = float(q_out)
                else:
                    gs = gt = q_pkg = 0.
                packages[k] = gs
                pkg_heat[k] = q_pkg
                sec[idx] += gs
                jac[idx] += gt
                q_b[idx] += q_pkg

            solid_conv_w = 0.0
            solid_rad_w = 0.0
            n_solids = len(self.solid_meshes)
            per_solid_conv = np.zeros(n_solids, dtype=np.float64)
            per_solid_rad = np.zeros(n_solids, dtype=np.float64)
            per_group_conv: dict[tuple[int, int], float] = {}
            per_group_rad: dict[tuple[int, int], float] = {}
            if self.solid_ext_nodes.size:
                u_s = rises[self.solid_ext_nodes]
                area_s = self.solid_ext_area_m2
                r_s = self.solid_ext_r_half
                eps_sig_s = (
                    self.solid_ext_emissivity * STEFAN_BOLTZMANN
                    if mats.include_radiation
                    else np.zeros_like(area_s)
                )
                h_ov_s = self.solid_ext_h_override
                has_ov = np.isfinite(h_ov_s)

                def _solid_hc(t_surf: np.ndarray) -> np.ndarray:
                    hc_out = np.empty_like(t_surf)
                    if np.any(has_ov):
                        hc_out[has_ov] = h_ov_s[has_ov]
                    if not np.all(has_ov):
                        no_ov = ~has_ov
                        for o_code, is_top_face, orient_str in (
                            (FACE_ORIENT_UP, True, top_orient),
                            (FACE_ORIENT_DOWN, False, bot_orient),
                            (2, True, "vertical"),
                        ):
                            m_o = no_ov & (self.solid_ext_orient == o_code)
                            if not np.any(m_o):
                                continue
                            if o_code == 2 and temp_dep_conv:
                                hc_out[m_o] = conv_fn(
                                    t_surf[m_o] - amb,
                                    conv_len_m,
                                    orient_str,
                                    ambient_temp_c=amb,
                                )
                            else:
                                hc_out[m_o] = _eval_face_h_conv(t_surf[m_o], is_top_face)
                    return hc_out

                # Vectorized surface film balance for all exposed 3D voxel faces.
                surf_s = u_s.copy()
                lo_s = np.minimum(np.minimum(0.0, d_rad), surf_s)
                hi_s = np.maximum(np.maximum(0.0, d_rad), surf_s)
                has_r_s = np.any(r_s > 0.0)
                for _ in range(60):
                    hc_s = _solid_hc(surf_s + amb)
                    ts_s = ta + surf_s
                    hr_s = eps_sig_s * (ts_s + t_rad_k) * (ts_s * ts_s + t_rad_k * t_rad_k)
                    slope_s = hc_s + 4.0 * eps_sig_s * (ts_s ** 3)
                    if not has_r_s:
                        break
                    err_s = surf_s + r_s * (hc_s * surf_s + hr_s * (surf_s - d_rad)) - u_s
                    ok_s = np.abs(err_s) <= 2.0e-12 * (1.0 + np.abs(u_s) + abs(d_rad))
                    if np.all(ok_s):
                        break
                    lo_s = np.where(err_s < 0.0, surf_s, lo_s)
                    hi_s = np.where(err_s > 0.0, surf_s, hi_s)
                    step_s = surf_s - err_s / (1.0 + r_s * slope_s)
                    surf_s = np.where(
                        ok_s,
                        surf_s,
                        np.where((step_s >= lo_s) & (step_s <= hi_s), step_s, 0.5 * (lo_s + hi_s)),
                    )
                else:
                    raise RuntimeError("3D solid surface film balance did not converge")
                sec_s = (hc_s + hr_s) / (1.0 + r_s * (hc_s + hr_s))
                tan_s = slope_s / (1.0 + r_s * slope_s)
                np.add.at(sec, self.solid_ext_nodes, sec_s * area_s)
                np.add.at(jac, self.solid_ext_nodes, tan_s * area_s)
                q_conv_f = hc_s * surf_s * area_s
                q_rad_f = hr_s * (surf_s - d_rad) * area_s
                q_tot_f = q_conv_f + q_rad_f
                np.add.at(q_b, self.solid_ext_nodes, q_tot_f)
                solid_conv_w = float(np.sum(q_conv_f))
                solid_rad_w = float(np.sum(q_rad_f))
                np.add.at(per_solid_conv, self.solid_ext_solid_idx, q_conv_f)
                np.add.at(per_solid_rad, self.solid_ext_solid_idx, q_rad_f)
                has_grp = self.solid_ext_group_idx >= 0
                if np.any(has_grp):
                    g_sids = self.solid_ext_solid_idx[has_grp]
                    g_gids = self.solid_ext_group_idx[has_grp]
                    g_qc = q_conv_f[has_grp]
                    g_qr = q_rad_f[has_grp]
                    for s_i, g_i in sorted(set(zip(g_sids.tolist(), g_gids.tolist(), strict=True))):
                        m_sg = (g_sids == s_i) & (g_gids == g_i)
                        per_group_conv[(s_i, g_i)] = float(np.sum(g_qc[m_sg]))
                        per_group_rad[(s_i, g_i)] = float(np.sum(g_qr[m_sg]))

            return (
                sec, jac, q_b, face_conv_w, rad_w, edge_w, packages, pkg_heat, h_face, foot,
                solid_conv_w, solid_rad_w, per_solid_conv, per_solid_rad,
                per_group_conv, per_group_rad,
            )

        static_diag = self.base_diag.copy()
        if self.board_sink_diag is not None:
            static_diag += self.board_sink_diag
        if self.solid_fixed_nodes.size:
            np.add.at(static_diag, self.solid_fixed_nodes, self.solid_fixed_g)
        if self.chassis_diag is not None:
            static_diag += self.chassis_diag
        if _cap_over_dt is not None:
            static_diag += _cap_over_dt
        rhs_eff = rhs.copy()
        if self.board_sink_rhs is not None:
            rhs_eff += self.board_sink_rhs
        if self.chassis_rhs is not None:
            rhs_eff += self.chassis_rhs
        # Evaluate the new physical boundary only once per accepted step.
        data = boundary(delta_t_flat)
        boundary_ok = False
        for rad_step in range(1, n_rad_loops + 1):
            check_solver_cancelled()
            rad_iters = rad_step
            sec, jac, q_b = data[:3]
            diag = static_diag + jac
            tangent_rhs = rhs_eff + jac * delta_t_flat - q_b

            if len(self._csr_diag_slots) == self.n_total:
                full_diag = diag + self._off_diag_contrib
                csr_data = self._base_csr_data.copy()
                csr_data[self._csr_diag_slots] = full_diag
                mat_csr = csr_matrix(
                    (csr_data, self._csr_indices, self._csr_indptr),
                    shape=(self.n_total, self.n_total),
                    copy=False,
                )
                if clamp_ids and reduced_csr_template is not None:
                    red_indptr, red_indices, red_base_data, red_diag_slots = reduced_csr_template
                    red_data = red_base_data.copy()
                    red_data[red_diag_slots] = full_diag[free]
                    n_free = len(red_diag_slots)
                    matrix = csr_matrix(
                        (red_data, red_indices, red_indptr),
                        shape=(n_free, n_free),
                        copy=False,
                    )
                else:
                    matrix = mat_csr[free][:, free] if clamp_ids else mat_csr
            else:
                mat_csr = coo_matrix(
                    (np.concatenate([diag, self.off_vals]),
                     (np.concatenate([self.diag_idx, self.off_rows]),
                      np.concatenate([self.diag_idx, self.off_cols]))),
                    shape=(self.n_total, self.n_total),
                ).tocsr()
                matrix = mat_csr[free][:, free] if clamp_ids else mat_csr

            x0_vec = delta_t_flat
            reduced_rhs = (tangent_rhs - mat_csr @ target)[free] if clamp_ids else tangent_rhs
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
            step_rtol: float | None = None
            if (
                nonlinear_bc
                and self.n_total >= 40_000
                and (not warm_started or projected or large_steady)
                # On subsequent electrical updates only losses change. A
                # loose first solve would force extra boundary iterations
                # even when the previous solution already meets tolerance.
                and not _feedback_update
                and rad_step < n_rad_loops
                and _cap_over_dt is None
            ):
                if rad_step == 1:
                    step_rtol = 1.0e-5 if projected else 1.0e-4
                elif rad_step == 2:
                    step_rtol = 1.0e-6 if projected else 1.0e-5
            delta_t_flat, solver_used, residual_norm = self._solve_spd(
                matrix,
                reduced_rhs,
                x0=x0_arg,
                rtol_override=step_rtol,
            )
            last_used_rtol = (
                float(step_rtol) if step_rtol is not None else float(self._spd_solver.rtol)
            )
            if clamp_ids:
                full = target.copy()
                full[free] = delta_t_flat
                delta_t_flat = full
            # Backtrack the physical residual (including the refreshed convection film).
            # Fixed clamp temperatures are imposed exactly, never under-relaxed.
            step_vec = delta_t_flat - x0_vec
            previous = np.linalg.norm((tangent_rhs - mat_csr @ x0_vec)[free])
            relax = 1.0
            for _ in range(35):
                candidate = x0_vec + relax * step_vec
                if clamp_ids:
                    candidate[fixed] = target[fixed]
                if np.all(candidate > -ta):
                    data = boundary(candidate)
                    phys_res = rhs_eff - mat_csr @ candidate + jac * candidate - data[2]
                    if (not nonlinear_bc or np.linalg.norm(phys_res[free]) <=
                            previous*(1-1e-4*relax) + max(1e-12, 1e-9*np.linalg.norm(rhs_eff))):
                        break
                relax *= .5
            else:
                # Never report a rejected iterate as converged.
                candidate = x0_vec
                data = boundary(candidate)
                delta_t_flat = candidate
                max_diff = math.inf
                break
            delta_t_flat = candidate
            max_diff = float(np.max(np.abs(candidate-x0_vec)))
            # Nonlinear balance cannot be resolved below the tolerance of the
            # final linear solve (large meshes may use iterative PCG).
            flux_tol = max(5e-11, 1e-10 * np.linalg.norm(rhs_eff),
                           self._spd_solver.rtol * np.linalg.norm(reduced_rhs))
            if not nonlinear_bc or (
                max_diff <= rad_tol_c
                and np.max(np.abs(phys_res[free]), initial=0.) <= flux_tol
                and last_used_rtol <= self._spd_solver.rtol
            ):
                boundary_ok = True
                break

        (
            sec_final,
            _,
            q_b_final,
            face_convection_heat_w,
            face_radiation_heat_w,
            edge_heat_w,
            g_top_solved,
            pkg_heat_solved,
            hs,
            films,
            solid_conv_heat_w,
            solid_rad_heat_w,
            per_solid_conv_w,
            per_solid_rad_w,
            per_group_conv_w,
            per_group_rad_w,
        ) = data
        face_heat_w = face_convection_heat_w + face_radiation_heat_w
        h_conv_top_last, h_conv_bot_last = hs
        h_eff_top_last, h_tot_bot_last = films
        # Keep the public multi-port thermal resistance a frozen SECANT response,
        # not the incremental conductance of the Newton tangent.
        matrix_solved: csr_matrix | None = None
        if _cap_over_dt is None:
            mat_csr_solved = (
                mat_csr + diags(sec_final - jac, format="csr")
                if np.any(sec_final != jac)
                else mat_csr
            )
            matrix_solved = mat_csr_solved[free][:, free] if clamp_ids else mat_csr_solved
        temp_c = amb + delta_t_flat[:self.n_grid].reshape(temp_c.shape)
        junc_temp_c = np.array(
            [amb + delta_t_flat[junc.node_idx] for junc in self.junction_specs],
            dtype=np.float64,
        )
        top_node_temp_c = np.array(
            [
                amb + delta_t_flat[junc.top_node_idx if junc.top_node_idx is not None else junc.node_idx]
                for junc in self.junction_specs
            ],
            dtype=np.float64,
        )
        out_power_map_w = power_map_w.copy()
        out_power_flat = out_power_map_w.ravel()
        device_results: list[DeviceThermalResult] = []

        for k, junc in enumerate(self.junction_specs):
            t_j = float(junc_temp_c[k])
            t_top = float(top_node_temp_c[k])
            eff_j_p = float(port_p[k])
            q_epad: float | None = None
            q_leads: float | None = None
            q_balls_in: float | None = None
            q_balls_out: float | None = None
            if junc.board_branches:
                heat_to_board_w = 0.0
                for br in junc.board_branches:
                    t_src = self.ambient_temp_c + float(delta_t_flat[br.src_node_idx])
                    t_b_br = self.ambient_temp_c + delta_t_flat[br.contact_nodes]
                    q_br_cells = br.g_cells * (t_src - t_b_br)
                    np.add.at(out_power_flat, br.cell_ids, q_br_cells)
                    q_br_tot = float(np.sum(q_br_cells))
                    heat_to_board_w += q_br_tot
                    if br.branch_kind == "epad":
                        q_epad = (q_epad or 0.0) + q_br_tot
                    elif br.branch_kind == "leads":
                        q_leads = (q_leads or 0.0) + q_br_tot
                    elif br.branch_kind == "bga_inner":
                        q_balls_in = (q_balls_in or 0.0) + q_br_tot
                    elif br.branch_kind == "bga_outer":
                        q_balls_out = (q_balls_out or 0.0) + q_br_tot
                contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
                t_b_cells = self.ambient_temp_c + delta_t_flat[contacts]
                t_board_eff = float(np.sum(junc.cell_weights * t_b_cells))
            else:
                contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
                t_b_cells = self.ambient_temp_c + delta_t_flat[contacts]
                t_board_eff = float(np.sum(junc.cell_weights * t_b_cells))
                q_cells = junc.g_cells * (t_j - t_b_cells)
                np.add.at(out_power_flat, junc.cell_ids, q_cells)
                heat_to_board_w = float(np.sum(q_cells))
            if junc.node_idx in self.junction_solid_branches:
                s_nodes, s_conds = self.junction_solid_branches[junc.node_idx]
                t_solid_c = self.ambient_temp_c + delta_t_flat[s_nodes]
                heat_to_top_w = float(np.sum(s_conds * (t_top - t_solid_c)))
            else:
                heat_to_top_w = float(pkg_heat_solved[k])
            case_top_temp_c = float(t_top) if junc.top_node_idx is not None else None
            ratio = heat_to_board_w / eff_j_p if eff_j_p > 0.0 else 1.0
            margin_c = (junc.tj_max_c - t_j) if junc.tj_max_c is not None else None
            over_temp = bool(junc.tj_max_c is not None and t_j > junc.tj_max_c)
            eb_rel_err = (
                abs(eff_j_p - (heat_to_board_w + heat_to_top_w)) / eff_j_p
                if eff_j_p > 0.0
                else 0.0
            )
            psi_jt_imp = (
                (t_j - case_top_temp_c) / eff_j_p
                if (case_top_temp_c is not None and eff_j_p > 0.0)
                else None
            )
            psi_jb_imp = (t_j - t_board_eff) / eff_j_p if eff_j_p > 0.0 else None
            device_results.append(
                DeviceThermalResult(
                    refdes=junc.refdes,
                    layer=junc.layer,
                    power_w=eff_j_p,
                    board_temp_c=t_board_eff,
                    junction_temp_c=t_j,
                    tj_max_c=junc.tj_max_c,
                    margin_c=margin_c,
                    over_temp=over_temp,
                    heat_to_board_w=heat_to_board_w,
                    heat_to_top_w=heat_to_top_w,
                    heat_to_board_ratio=ratio,
                    model_kind="2r",
                    case_top_temp_c=case_top_temp_c,
                    heat_to_epad_w=q_epad,
                    heat_to_leads_w=q_leads,
                    heat_to_balls_inner_w=q_balls_in,
                    heat_to_balls_outer_w=q_balls_out,
                    psi_jt_implied_c_per_w=psi_jt_imp,
                    psi_jb_implied_c_per_w=psi_jb_imp,
                    psi_jt_spec_c_per_w=junc.psi_jt_spec_c_per_w,
                    psi_jb_spec_c_per_w=junc.psi_jb_spec_c_per_w,
                    energy_balance_rel_err=eb_rel_err,
                    network_topology=junc.network_topology,
                )
            )

        for s_idx, surf in enumerate(self.surface_specs):
            eff_s_p = float(port_p[n_junc + s_idx])
            contact_t = self.ambient_temp_c + delta_t_flat[surf.contact_nodes]
            t_board_eff = float(np.sum(surf.cell_weights * contact_t))
            # No junction node exists. Neither a case limit nor theta_JA from
            # a reference board permits comparing a pad temperature with Tj,max.
            device_results.append(
                DeviceThermalResult(
                    refdes=surf.refdes,
                    layer=surf.layer,
                    power_w=eff_s_p,
                    board_temp_c=t_board_eff,
                    junction_temp_c=None,
                    tj_max_c=surf.tj_max_c,
                    margin_c=None,
                    over_temp=False,
                    heat_to_board_w=eff_s_p,
                    heat_to_top_w=0.0,
                    heat_to_board_ratio=1.0,
                    model_kind="surface",
                    energy_balance_rel_err=0.0,
                    network_topology="surface",
                )
            )

        solid_fixed_bc_heat_w = 0.0
        per_solid_fixed_w = np.zeros(len(self.solid_meshes), dtype=np.float64)
        if self.solid_fixed_nodes.size:
            t_fix_nodes_c = self.ambient_temp_c + delta_t_flat[self.solid_fixed_nodes]
            q_fix_f = self.solid_fixed_g * (t_fix_nodes_c - self.solid_fixed_temp_c)
            solid_fixed_bc_heat_w = float(np.sum(q_fix_f))
            np.add.at(per_solid_fixed_w, self.solid_fixed_solid_idx, q_fix_f)

        solid_results: dict[str, Solid3DThermalResult] = {}
        group_port_idx_map = {
            (s_i, g_i): n_junc + n_surf + p_off
            for p_off, (s_i, g_i, _rec) in enumerate(self._solid_group_ports)
        }
        for s_idx, (mesh_s, s_off) in enumerate(
            zip(self.solid_meshes, self.solid_node_offsets, strict=True)
        ):
            if mesh_s.group_records:
                for g_i, rec in enumerate(mesh_s.group_records):
                    v_nodes = s_off + rec.local_cell_ids
                    v_temps = self.ambient_temp_c + delta_t_flat[v_nodes]
                    v_vols = mesh_s.volumes_m3[rec.local_cell_ids]
                    v_tot = float(np.sum(v_vols))
                    v_peak = float(np.max(v_temps))
                    v_mean = (
                        float(np.sum(v_temps * v_vols) / v_tot)
                        if v_tot > 0.0
                        else float(np.mean(v_temps))
                    )
                    v_min = float(np.min(v_temps))
                    v_cap = float(np.sum(mesh_s.rho_cp_j_per_m3k[rec.local_cell_ids] * v_vols))
                    die_peak = (
                        float(np.max(self.ambient_temp_c + delta_t_flat[s_off + rec.local_die_cell_ids]))
                        if rec.local_die_cell_ids.size > 0
                        else None
                    )
                    port_idx = group_port_idx_map.get((s_idx, g_i))
                    eff_v_p = float(port_p[port_idx]) if port_idx is not None else 0.0
                    c_rec = self.solid_group_contacts.get((s_idx, g_i))
                    if c_rec is not None and c_rec[0].size > 0:
                        c_vox, c_pcb, c_g, c_area, c_layer = c_rec
                        pcb_t = self.ambient_temp_c + delta_t_flat[c_pcb]
                        vox_t = self.ambient_temp_c + delta_t_flat[c_vox]
                        a_sum = float(np.sum(c_area))
                        t_pcb_eff = float(np.sum(c_area * pcb_t) / max(a_sum, 1.0e-30))
                        q_to_board = float(np.sum(c_g * (vox_t - pcb_t)))
                        contact_area_mm2 = a_sum * 1.0e6
                        dev_layer = c_layer
                    else:
                        t_pcb_eff = v_mean
                        q_to_board = 0.0
                        contact_area_mm2 = 0.0
                        dev_layer = rec.layer
                    q_conv_g = float(per_group_conv_w.get((s_idx, g_i), 0.0))
                    q_rad_g = float(per_group_rad_w.get((s_idx, g_i), 0.0))
                    q_to_amb = q_conv_g + q_rad_g
                    t_j_rep = die_peak if die_peak is not None else v_peak
                    margin_c = (rec.tj_max_c - t_j_rep) if rec.tj_max_c is not None else None
                    over_temp = bool(rec.tj_max_c is not None and t_j_rep > rec.tj_max_c)
                    ratio = q_to_board / eff_v_p if eff_v_p > 0.0 else 0.0
                    solid_results[rec.refdes] = Solid3DThermalResult(
                        name=rec.refdes,
                        node_ids=v_nodes,
                        centers_mm=mesh_s.centers_mm[rec.local_cell_ids],
                        cell_sizes_mm=mesh_s.sizes_mm[rec.local_cell_ids],
                        temperatures_c=v_temps,
                        peak_temp_c=v_peak,
                        mean_temp_c=v_mean,
                        min_temp_c=v_min,
                        total_volume_m3=v_tot,
                        heat_capacity_j_per_k=v_cap,
                        power_in_w=eff_v_p,
                        convection_heat_w=q_conv_g,
                        radiation_heat_w=q_rad_g,
                        fixed_bc_heat_w=0.0,
                        surface_area_scale=mesh_s.surface_area_scale,
                        refdes=rec.refdes,
                        solid_names=rec.solid_names,
                        voxel_count=int(v_nodes.size),
                        die_peak_temp_c=die_peak,
                        pcb_contact_temp_c=t_pcb_eff if c_rec is not None and c_rec[0].size > 0 else None,
                        pcb_contact_area_mm2=contact_area_mm2,
                        exterior_area_mm2=rec.exterior_area_mm2,
                        heat_to_board_w=q_to_board,
                        heat_to_ambient_w=q_to_amb,
                        warnings=rec.warnings,
                    )
                    if port_idx is not None:
                        device_results.append(
                            DeviceThermalResult(
                                refdes=rec.refdes,
                                layer=dev_layer,
                                power_w=eff_v_p,
                                board_temp_c=t_pcb_eff,
                                junction_temp_c=t_j_rep,
                                tj_max_c=rec.tj_max_c,
                                margin_c=margin_c,
                                over_temp=over_temp,
                                heat_to_board_w=q_to_board,
                                heat_to_top_w=q_to_amb,
                                heat_to_board_ratio=ratio,
                                model_kind="3d_voxel",
                            )
                        )
                continue

            s_node_ids = np.arange(s_off, s_off + mesh_s.n_cells, dtype=np.int32)
            s_temps = self.ambient_temp_c + delta_t_flat[s_node_ids]
            v_tot = float(np.sum(mesh_s.volumes_m3))
            s_mean = (
                float(np.sum(s_temps * mesh_s.volumes_m3) / v_tot)
                if v_tot > 0.0
                else float(np.mean(s_temps))
            )
            s_cap = float(np.sum(mesh_s.rho_cp_j_per_m3k * mesh_s.volumes_m3))
            s_pin = float(np.sum(mesh_s.patch_rhs_w)) * patch_scale
            solid_results[mesh_s.name] = Solid3DThermalResult(
                name=mesh_s.name,
                node_ids=s_node_ids,
                centers_mm=mesh_s.centers_mm,
                cell_sizes_mm=mesh_s.sizes_mm,
                temperatures_c=s_temps,
                peak_temp_c=float(np.max(s_temps)),
                mean_temp_c=s_mean,
                min_temp_c=float(np.min(s_temps)),
                total_volume_m3=v_tot,
                heat_capacity_j_per_k=s_cap,
                power_in_w=s_pin,
                convection_heat_w=float(per_solid_conv_w[s_idx]),
                radiation_heat_w=float(per_solid_rad_w[s_idx]),
                fixed_bc_heat_w=float(per_solid_fixed_w[s_idx]),
                surface_area_scale=mesh_s.surface_area_scale,
            )

        device_results.sort(key=lambda d: d.refdes)

        if _cap_over_dt is None:
            self.thermal_resistance_matrix = None
            self._last_converged_matrix = matrix_solved
            self._last_converged_free = free
            self._last_converged_clamped = bool(clamp_ids)
            self._single_port_w = (
                float(port_p[0])
                if (
                    len(self.port_refs) == 1
                    and not clamp_ids
                    and joule_power_map_w is None
                    and self.chassis_rhs is None
                    and self.board_sink_rhs is None
                    and d_rad == 0.0
                )
                else 0.0
            )
        self._last_delta_t_flat = delta_t_flat
        if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
            on_b = self.board_area_fraction > 0.0
            ht_min = float(np.min(np.broadcast_to(h_eff_top_last, (self.ny, self.nx))[on_b]))
            hb_min = float(np.min(np.broadcast_to(h_tot_bot_last, (self.ny, self.nx))[on_b]))
        else:
            ht_min = float(np.min(h_eff_top_last))
            hb_min = float(np.min(h_tot_bot_last))
        self._last_min_h_eff_w_per_m2k = max(min(ht_min, hb_min), 1.0e-3)

        temp_rise_c = temp_c - self.ambient_temp_c
        peak_map = temp_c
        if len(self.sec_all_nodes):
            peak_map = temp_c.copy()
            np.maximum.at(
                peak_map.reshape(self.n_layers, -1),
                (self.sec_all_layers, self.sec_all_cells),
                self.ambient_temp_c + delta_t_flat[self.sec_all_nodes],
            )
        if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
            on_board = self.board_area_fraction > 0.0
            peak_temp_c = float(np.max(peak_map[:, on_board]))
        else:
            peak_temp_c = float(np.max(peak_map))
        peak_temp_rise_c = peak_temp_c - self.ambient_temp_c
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
            temperature_c=peak_map,
            ambient_temp_c=self.ambient_temp_c,
            power_map_w=out_power_map_w,
            top_n=eff_top_n,
            min_separation_mm=self.min_hotspot_separation_mm,
            board_area_fraction=self.board_area_fraction,
        )

        # Solid results and 3D voxel device results were assembled above.

        board_sink_heat_w = (
            float(
                np.sum(
                    self.board_sink_diag * delta_t_flat
                    - (self.board_sink_rhs if self.board_sink_rhs is not None else 0.0)
                )
            )
            if self.board_sink_diag is not None
            else 0.0
        )
        chassis_heat_w = (
            float(
                np.sum(
                    self.chassis_diag * delta_t_flat
                    - (self.chassis_rhs if self.chassis_rhs is not None else 0.0)
                )
            )
            if self.chassis_diag is not None
            else 0.0
        )
        top_package_heat_w = float(np.sum(pkg_heat_solved))
        ambient_heat_w = (
            face_heat_w
            + edge_heat_w
            + board_sink_heat_w
            + top_package_heat_w
            + solid_conv_heat_w
            + solid_rad_heat_w
        )
        storage_heat_w = (
            float(np.sum(_cap_over_dt * (delta_t_flat - _prev_delta_t)))
            if (_cap_over_dt is not None and _prev_delta_t is not None)
            else 0.0
        )
        if self.board_area_fraction is not None and float(self.board_area_fraction.sum()) > 0.0:
            w_h = self.board_area_fraction
            w_h_sum = float(w_h.sum())
            mean_h_top = float(
                np.sum(np.broadcast_to(h_conv_top_last, (self.ny, self.nx)) * w_h) / w_h_sum
            )
            mean_h_bot = float(
                np.sum(np.broadcast_to(h_conv_bot_last, (self.ny, self.nx)) * w_h) / w_h_sum
            )
        else:
            mean_h_top = float(np.mean(h_conv_top_last))
            mean_h_bot = float(np.mean(h_conv_bot_last))
        if clamp_ids:
            clamp_residual = rhs_eff + jac * delta_t_flat - q_b_final - mat_csr @ delta_t_flat
            removed = [float(clamp_residual[ids].sum()) for ids in clamp_ids]
        else:
            removed = []
        return Thermal25DResult(
            ambient_heat_w=ambient_heat_w,
            peak_map_c=peak_map if peak_map is not temp_c else None,
            face_convection_heat_w=face_convection_heat_w,
            face_radiation_heat_w=face_radiation_heat_w,
            edge_heat_w=edge_heat_w,
            board_sink_heat_w=board_sink_heat_w,
            chassis_heat_w=chassis_heat_w,
            top_package_heat_w=top_package_heat_w,
            storage_heat_w=storage_heat_w,
            mean_h_conv_top_w_per_m2k=mean_h_top,
            mean_h_conv_bottom_w_per_m2k=mean_h_bot,
            clamp_heat_w=removed,
            heat_balance_error_w=abs(
                ambient_heat_w
                + chassis_heat_w
                + solid_fixed_bc_heat_w
                + sum(removed)
                + storage_heat_w
                - total_power_w
            ),
            boundary_converged=boundary_ok,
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
            solid_results=solid_results,
            solid_convection_heat_w=solid_conv_heat_w,
            solid_radiation_heat_w=solid_rad_heat_w,
            solid_fixed_bc_heat_w=solid_fixed_bc_heat_w,
            solid_3d_warnings=self.solid_3d_warnings,
        )

    @_model_transaction
    def compute_device_self_rth_c_per_w(self) -> dict[str, float]:
        """Return the diagonal of Q.T @ A_work^-1 @ Q (frozen secant boundary).

        The off-diagonals are receiver-by-source K/W. This is not the
        derivative of convection/radiation with respect to temperature.
        """
        matrix = getattr(self, "_last_converged_matrix", None)
        count = len(self.port_refs)
        if matrix is None or not count:
            return {}
        if self.thermal_resistance_matrix is None:
            q = self.heat_injection
            if self._last_converged_clamped:
                q = q[self._last_converged_free, :].tocsc()
            n = matrix.shape[0]
            response = np.zeros((count, count))
            if n:
                width = port_panel_width(n, count)
                use_schur_panel = (
                    self._schur_hierarchy is not None
                    and self._schur_shape == matrix.shape
                    and self._schur_hierarchy.try_update_diagonal(matrix)
                )
                apply = None
                if not use_schur_panel:
                    if self._lu_factor is not None and self._lu_shape == matrix.shape:
                        apply = self._lu_factor.solve
                    else:
                        if self._amg_hierarchy is None or self._amg_shape != matrix.shape:
                            self._build_amg(matrix)
                        if width == 1 and self._amg_precond is not None:
                            def apply(b):
                                return self._amg_precond.matvec(b[:, 0]).reshape(-1, 1)
                        else:
                            apply = amg_block_preconditioner(self._amg_hierarchy)
                # For a single isolated source the converged temperature
                # rise divided by watts is already an excellent A^-1 q.
                # The same true residual check still applies to this guess.
                warm = self._port_solutions
                if self._single_port_w > 0:
                    warm = self._last_delta_t_flat[:, None] / self._single_port_w
                for start in range(0, count, width):
                    check_solver_cancelled()
                    cols = slice(start, start + width)
                    rhs = q[:, cols].toarray(order="C")
                    initial = warm if warm is not None and warm.shape == rhs.shape else None
                    if use_schur_panel and self._schur_hierarchy is not None:
                        try:
                            cpu_n = os.cpu_count() or 1
                            rth_workers = (
                                1
                                if (_is_nested_pool_context() or rhs.shape[1] <= 1 or cpu_n < 4)
                                else min(rhs.shape[1], 4, max(1, cpu_n // 2 - 1))
                            )
                            solved, _, _ = self._schur_hierarchy.solve_exact_columns(
                                matrix, rhs, initial, 250, 1.0e-7, rth_workers
                            )
                            # Enforce solve_panel's full-system, per-column contract.
                            residual = np.linalg.norm(matrix @ solved - rhs, axis=0)
                            tolerance = np.maximum(1e-12, 1e-7 * np.linalg.norm(rhs, axis=0))
                            if not np.all(residual <= tolerance):
                                raise ArithmeticError("Thermal port Schur residual too large")
                        except ArithmeticError:
                            if self._amg_hierarchy is None or self._amg_shape != matrix.shape:
                                self._build_amg(matrix)
                            apply = amg_block_preconditioner(self._amg_hierarchy)
                            use_schur_panel = False
                            solved = solve_panel(matrix, rhs, apply, initial)
                    else:
                        assert apply is not None
                        solved = solve_panel(matrix, rhs, apply, initial)
                    response[:, cols] = q.T @ solved
                    if width == count and solved.nbytes <= 32 * MIB:
                        self._port_solutions = solved
            self.thermal_resistance_matrix = response
        diagonal = self.thermal_resistance_matrix.diagonal()
        return {
            ref: max(float(r), 1.e-6)
            for ref, r in zip(self.port_refs, diagonal, strict=True)
        }

    def _build_node_heat_capacity_j_per_k(
        self,
        *,
        rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
        rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
        junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
        use_default_junction_capacitance: bool = True,
    ) -> np.ndarray:
        if not math.isfinite(rho_cp_cu_j_per_m3k) or rho_cp_cu_j_per_m3k <= 0.0:
            raise ValueError("rho_cp_cu_j_per_m3k must be positive and finite.")
        if not math.isfinite(rho_cp_fr4_j_per_m3k) or rho_cp_fr4_j_per_m3k <= 0.0:
            raise ValueError("rho_cp_fr4_j_per_m3k must be positive and finite.")
        if self.node_vol_cu_m3 is not None and self.node_vol_fr4_m3 is not None:
            cap = (
                float(rho_cp_cu_j_per_m3k) * self.node_vol_cu_m3
                + float(rho_cp_fr4_j_per_m3k) * self.node_vol_fr4_m3
            )
        else:
            cap = np.zeros(self.n_total, dtype=np.float64)
            t_b = mm_to_m(self.default_board_thickness_mm) / max(self.n_layers, 1)
            cap[: self.n_grid] = float(rho_cp_fr4_j_per_m3k) * self.cell_area_m2 * t_b

        if self.solid_heat_cap_j_per_k is not None:
            cap += self.solid_heat_cap_j_per_k

        if isinstance(junction_capacitance_j_per_k, Mapping):
            for junc in self.junction_specs:
                raw_cj = junction_capacitance_j_per_k.get(junc.refdes)
                if raw_cj is not None:
                    c_j = float(raw_cj)
                elif junc.package_capacitance_j_per_k is not None:
                    c_j = float(junc.package_capacitance_j_per_k)
                elif junc.solid_attached and junc.body_area_m2 > 0.0:
                    pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                    c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
                elif use_default_junction_capacitance:
                    c_j = estimate_junction_capacitance_j_per_k(junc.package_family, junc.body_area_m2)
                else:
                    c_j = 0.0
                if not math.isfinite(c_j) or c_j < 0.0:
                    raise ValueError(
                        f"Junction capacitance for {junc.refdes!r} must be non-negative finite."
                    )
                cap[junc.node_idx] = c_j
        elif junction_capacitance_j_per_k is None:
            for junc in self.junction_specs:
                if junc.package_capacitance_j_per_k is not None:
                    c_j = float(junc.package_capacitance_j_per_k)
                elif junc.solid_attached and junc.body_area_m2 > 0.0:
                    pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                    c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
                elif use_default_junction_capacitance:
                    c_j = estimate_junction_capacitance_j_per_k(junc.package_family, junc.body_area_m2)
                else:
                    c_j = 0.0
                if not math.isfinite(c_j) or c_j < 0.0:
                    raise ValueError(
                        f"Junction capacitance for {junc.refdes!r} must be non-negative finite."
                    )
                cap[junc.node_idx] = c_j
        else:
            c_j_default = float(junction_capacitance_j_per_k)
            if not math.isfinite(c_j_default) or c_j_default < 0.0:
                raise ValueError("junction_capacitance_j_per_k must be non-negative finite.")
            for junc in self.junction_specs:
                if c_j_default > 0.0:
                    c_j = c_j_default
                elif junc.package_capacitance_j_per_k is not None:
                    c_j = float(junc.package_capacitance_j_per_k)
                elif junc.solid_attached and junc.body_area_m2 > 0.0:
                    pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                    c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
                else:
                    c_j = 0.0
                cap[junc.node_idx] = c_j
        return cap

    @_model_transaction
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
        """Backward-Euler transient / pulsed 2.5D thermal FVM: (C/dt + G(T)) dT^{n+1} = (C/dt) dT^n + P(t^{n+1})."""
        if time_points_s is not None:
            raw_t = np.asarray(time_points_s, dtype=np.float64).ravel()
            if raw_t.size == 0 or not np.all(np.isfinite(raw_t)):
                raise ValueError("time_points_s must be non-empty and finite.")
            if raw_t[0] < 0.0:
                raise ValueError("time_points_s must be non-negative.")
            times_s = np.r_[0.0, raw_t] if raw_t[0] > 0.0 else raw_t.copy()
            if len(times_s) < 2 or np.any(np.diff(times_s) <= 0.0):
                raise ValueError("time_points_s must be strictly increasing with at least one step > 0.")
        else:
            if duration_s is None or not math.isfinite(duration_s) or duration_s <= 0.0:
                raise ValueError("duration_s must be positive and finite when time_points_s is omitted.")
            breakpoints: list[float] = []
            if device_waveforms:
                for wf in device_waveforms.values():
                    breakpoints.extend(extract_waveform_breakpoints(wf, float(duration_s)))
            times_s = build_piecewise_uniform_time_grid(
                float(duration_s),
                dt_s=dt_s,
                n_steps=n_steps,
                time_grid_mode=time_grid_mode,
                breakpoints_s=breakpoints,
            )

        cap_vec = self._build_node_heat_capacity_j_per_k(
            rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
            rho_cp_fr4_j_per_m3k=rho_cp_fr4_j_per_m3k,
            junction_capacitance_j_per_k=junction_capacitance_j_per_k,
            use_default_junction_capacitance=use_default_junction_capacitance,
        )
        total_cap = float(np.sum(cap_vec))

        if initial_temp_c is None:
            t0_grid = np.full(
                (self.n_layers, self.ny, self.nx), self.ambient_temp_c, dtype=np.float64
            )
        elif np.ndim(initial_temp_c) == 0:
            val0 = float(initial_temp_c)
            if not math.isfinite(val0):
                raise ValueError("initial_temp_c must be finite.")
            t0_grid = np.full((self.n_layers, self.ny, self.nx), val0, dtype=np.float64)
        else:
            t0_grid = np.asarray(initial_temp_c, dtype=np.float64).copy()
            if t0_grid.shape != (self.n_layers, self.ny, self.nx):
                raise ValueError(
                    f"initial_temp_c shape {t0_grid.shape} != {(self.n_layers, self.ny, self.nx)}."
                )
            if not np.all(np.isfinite(t0_grid)):
                raise ValueError("initial_temp_c array must contain only finite values.")

        delta_t = np.zeros(self.n_total, dtype=np.float64)
        delta_t[: self.n_grid] = (t0_grid - self.ambient_temp_c).ravel()
        if self.n_solid_voxels > 0 and initial_temp_c is not None:
            t0_solid = (
                float(initial_temp_c) if np.ndim(initial_temp_c) == 0 else float(np.mean(t0_grid))
            )
            delta_t[self.solid_node_start : self.solid_node_start + self.n_solid_voxels] = (
                t0_solid - self.ambient_temp_c
            )
        if len(self.sec_all_nodes):
            delta_t[self.sec_all_nodes] = (
                t0_grid.reshape(self.n_layers, -1)[self.sec_all_layers, self.sec_all_cells]
                - self.ambient_temp_c
            )

        for junc in self.junction_specs:
            if isinstance(initial_junction_temp_c, Mapping) and junc.refdes in initial_junction_temp_c:
                tj0 = float(initial_junction_temp_c[junc.refdes])
                if not math.isfinite(tj0):
                    raise ValueError(
                        f"initial_junction_temp_c[{junc.refdes!r}] must be finite."
                    )
            elif isinstance(initial_junction_temp_c, (int, float)):
                tj0 = float(initial_junction_temp_c)
                if not math.isfinite(tj0):
                    raise ValueError("initial_junction_temp_c must be finite.")
            else:
                contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
                tj0 = self.ambient_temp_c + float(np.sum(junc.cell_weights * delta_t[contacts]))
            delta_t[junc.node_idx] = tj0 - self.ambient_temp_c
            for extra_idx in junc.internal_node_indices:
                delta_t[extra_idx] = tj0 - self.ambient_temp_c

        if self.n_solid_voxels > 0 and initial_temp_c is not None and np.ndim(initial_temp_c) != 0:
            t0_mean = float(np.mean(t0_grid))
            delta_t[self.solid_node_start : self.solid_node_start + self.n_solid_voxels] = (
                t0_mean - self.ambient_temp_c
            )

        n_pts = len(times_s)
        peak_traj = np.empty(n_pts, dtype=np.float64)
        mean_traj = np.empty(n_pts, dtype=np.float64)
        power_traj = np.zeros(n_pts, dtype=np.float64)
        storage_traj = np.zeros(n_pts, dtype=np.float64)
        balance_err_traj = np.zeros(n_pts, dtype=np.float64)
        converged_traj = np.ones(n_pts, dtype=bool)
        dev_traj: dict[str, np.ndarray] = {
            j.refdes: np.empty(n_pts, dtype=np.float64) for j in self.junction_specs
        }
        for _s_idx, _g_i, rec in self._solid_group_ports:
            dev_traj[rec.refdes] = np.empty(n_pts, dtype=np.float64)
        board_traj = {
            name: np.empty(n_pts, dtype=np.float64) for name in self.port_refs
        }
        solid_peak_traj: dict[str, np.ndarray] = {}
        for m_s, s_off in zip(self.solid_meshes, self.solid_node_offsets, strict=True):
            if m_s.group_records:
                for rec in m_s.group_records:
                    arr_g = np.empty(n_pts, dtype=np.float64)
                    arr_g[0] = float(
                        np.max(self.ambient_temp_c + delta_t[s_off + rec.local_cell_ids])
                    )
                    solid_peak_traj[rec.refdes] = arr_g
            else:
                arr_s = np.empty(n_pts, dtype=np.float64)
                arr_s[0] = float(
                    np.max(self.ambient_temp_c + delta_t[s_off : s_off + m_s.n_cells])
                )
                solid_peak_traj[m_s.name] = arr_s
        dev_power_traj = {
            name: np.zeros(n_pts, dtype=np.float64) for name in self.port_refs
        }

        if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
            on_b = self.board_area_fraction > 0.0
            peak_traj[0] = float(np.max(t0_grid[:, on_b]))
            w_m = self.board_area_fraction[None, :, :]
            mean_traj[0] = float(np.sum(t0_grid * w_m) / (self.n_layers * float(w_m.sum())))
        else:
            peak_traj[0] = float(np.max(t0_grid))
            mean_traj[0] = float(np.mean(t0_grid))
        for junc in self.junction_specs:
            dev_traj[junc.refdes][0] = self.ambient_temp_c + float(delta_t[junc.node_idx])
        for device in (*self.junction_specs, *self.surface_specs):
            contacts = device.cell_ids if device.contact_nodes is None else device.contact_nodes
            board_traj[device.refdes][0] = self.ambient_temp_c + float(
                np.sum(device.cell_weights * delta_t[contacts])
            )
        for s_idx, g_i, rec in self._solid_group_ports:
            s_off = self.solid_node_offsets[s_idx]
            v_nodes = s_off + rec.local_cell_ids
            dev_traj[rec.refdes][0] = self.ambient_temp_c + float(np.max(delta_t[v_nodes]))
            c_rec = self.solid_group_contacts.get((s_idx, g_i))
            if c_rec is not None and c_rec[1].size > 0:
                c_pcb, c_area = c_rec[1], c_rec[3]
                a_sum = float(np.sum(c_area))
                board_traj[rec.refdes][0] = self.ambient_temp_c + float(
                    np.sum(c_area * delta_t[c_pcb]) / max(a_sum, 1.0e-30)
                )
            else:
                board_traj[rec.refdes][0] = self.ambient_temp_c + float(np.mean(delta_t[v_nodes]))

        if isinstance(joule_temp_coeff_per_k, bool):
            raise ValueError("joule_temp_coeff_per_k must be a finite non-negative number.")
        alpha_cu = float(joule_temp_coeff_per_k)
        if not math.isfinite(alpha_cu) or alpha_cu < 0.0:
            raise ValueError("joule_temp_coeff_per_k must be a finite non-negative number.")

        ref_temp_grid: np.ndarray | float | None = None
        if joule_ref_temp_c is not None:
            if isinstance(joule_ref_temp_c, bool):
                raise ValueError("joule_ref_temp_c must be a finite temperature or array.")
            if np.ndim(joule_ref_temp_c) == 0:
                ref_val = float(joule_ref_temp_c)
                if not math.isfinite(ref_val):
                    raise ValueError("joule_ref_temp_c must be finite.")
                ref_temp_grid = ref_val
            else:
                ref_arr = np.asarray(joule_ref_temp_c, dtype=np.float64)
                if ref_arr.shape != (self.n_layers, self.ny, self.nx):
                    raise ValueError(
                        f"joule_ref_temp_c shape {ref_arr.shape} != {(self.n_layers, self.ny, self.nx)}."
                    )
                if not np.all(np.isfinite(ref_arr)):
                    raise ValueError("joule_ref_temp_c array must contain only finite values.")
                ref_temp_grid = ref_arr

        has_per_device_power = device_power_scale is not None or bool(device_waveforms)

        def _eval_power_at(
            t_val: float,
            step_temp_c: np.ndarray | None = None,
        ) -> tuple[float, np.ndarray | None, np.ndarray | None]:
            sc = float(power_scale(t_val)) if callable(power_scale) else float(power_scale)
            if not math.isfinite(sc) or sc < 0.0:
                raise ValueError("power_scale must evaluate to a non-negative finite number.")
            if has_per_device_power:
                dyn_scales = (
                    device_power_scale(t_val) if callable(device_power_scale) else None
                )
                port_p = np.empty(len(self.port_refs), dtype=np.float64)
                for idx, ref in enumerate(self.port_refs):
                    dev_sc = sc
                    if device_waveforms and ref in device_waveforms:
                        dev_sc *= evaluate_power_waveform(device_waveforms[ref], t_val)
                    if dyn_scales is not None and ref in dyn_scales:
                        dev_sc *= float(dyn_scales[ref])
                    elif isinstance(device_power_scale, Mapping) and ref in device_power_scale:
                        entry = device_power_scale[ref]
                        dev_sc *= float(entry(t_val)) if callable(entry) else float(entry)
                    if not math.isfinite(dev_sc) or dev_sc < 0.0:
                        raise ValueError(
                            f"Device power scale for {ref!r} must be non-negative finite."
                        )
                    port_p[idx] = float(self.port_power_w[idx]) * dev_sc
            else:
                port_p = None

            if joule_power_scale is not None:
                j_sc = (
                    float(joule_power_scale(t_val))
                    if callable(joule_power_scale)
                    else float(joule_power_scale)
                )
                if not math.isfinite(j_sc) or j_sc < 0.0:
                    raise ValueError("joule_power_scale must be non-negative finite.")
            else:
                j_sc = sc

            if callable(joule_power_map_w):
                jm = joule_power_map_w(t_val)
                j_base = None if jm is None else np.asarray(jm, dtype=np.float64)
            elif joule_power_map_w is not None:
                j_base = np.asarray(joule_power_map_w, dtype=np.float64)
            else:
                j_base = None

            if j_base is not None:
                if not np.all(np.isfinite(j_base)):
                    raise ValueError("joule_power_map_w must contain only finite values.")
                if ref_temp_grid is not None and step_temp_c is not None and alpha_cu != 0.0:
                    rho_scale = np.maximum(0.1, 1.0 + alpha_cu * (step_temp_c - ref_temp_grid))
                    j_eff = (j_base * rho_scale) * j_sc
                else:
                    j_eff = j_base * j_sc
            else:
                j_eff = None
            return sc, port_p, j_eff

        sc0, port_p0, j0 = _eval_power_at(float(times_s[0]), t0_grid)
        solid_patch_p0 = (
            float(np.sum(sc0 * self.solid_patch_rhs_w))
            if self.solid_patch_rhs_w is not None
            else 0.0
        )
        if port_p0 is not None:
            for idx, ref in enumerate(self.port_refs):
                dev_power_traj[ref][0] = float(port_p0[idx])
            power_traj[0] = (
                float(np.sum(port_p0))
                + solid_patch_p0
                + (float(np.sum(j0)) if j0 is not None else 0.0)
            )
        else:
            for idx, ref in enumerate(self.port_refs):
                dev_power_traj[ref][0] = float(self.port_power_w[idx]) * sc0
            power_traj[0] = (
                float(np.sum(self.device_power_map_w)) * sc0
                + sum(j.power_w for j in self.junction_specs) * sc0
                + sum(rec.power_w for _, _, rec in self._solid_group_ports) * sc0
                + solid_patch_p0
                + (float(np.sum(j0)) if j0 is not None else 0.0)
            )

        # Determine which step indices to record as snapshots when bounded by max_snapshots.
        snap_step_set: set[int] | None = None
        if record_snapshots:
            if max_snapshots is not None:
                cap_snaps = max(0, int(max_snapshots))
                if cap_snaps == 0:
                    snap_step_set = set()
                elif n_pts - 1 <= cap_snaps:
                    snap_step_set = set(range(1, n_pts))
                else:
                    idxs = np.unique(
                        np.round(np.linspace(1, n_pts - 1, cap_snaps)).astype(int)
                    )
                    snap_step_set = {int(i) for i in idxs}
            else:
                snap_step_set = set(range(1, n_pts))

        # Isolate transient C/dt preconditioner from steady-state factorizations.
        saved_lu = (self._lu_factor, self._lu_precond, self._lu_shape)
        saved_amg = (self._amg_precond, self._amg_shape, self._amg_hierarchy)
        saved_schur = (self._schur_hierarchy, self._schur_shape)
        saved_delta = self._last_delta_t_flat
        saved_h = self._last_min_h_eff_w_per_m2k
        self._lu_factor = None
        self._lu_precond = None
        self._lu_shape = None
        self._amg_precond = None
        self._amg_shape = None
        self._amg_hierarchy = None
        self._schur_hierarchy = None
        self._schur_shape = None

        snapshots: list[Thermal25DResult] = []
        snapshot_times: list[float] = []
        last_res: Thermal25DResult | None = None
        last_dt: float | None = None
        last_bucket: int | None = None
        precond_builds = 0
        max_precond_buckets = 2 if self.n_total >= 100_000 else 4
        log_dt_ratio = math.log(1.25)
        precond_cache: OrderedDict[int, tuple[Any, ...]] = OrderedDict()
        try:
            for k in range(1, n_pts):
                check_solver_cancelled()
                t_next = float(times_s[k])
                dt_step = float(times_s[k] - times_s[k - 1])
                if (
                    last_dt is not None
                    and last_bucket is not None
                    and math.isclose(dt_step, last_dt, rel_tol=1.0e-9)
                ):
                    dt_bucket = last_bucket
                else:
                    dt_bucket = round(math.log(max(dt_step, 1.0e-300)) / log_dt_ratio)
                last_dt = dt_step
                last_bucket = dt_bucket
                cached_state = precond_cache.get(dt_bucket)
                if cached_state is not None:
                    precond_cache.move_to_end(dt_bucket)
                    (
                        self._lu_factor,
                        self._lu_precond,
                        self._lu_shape,
                        self._amg_precond,
                        self._amg_shape,
                        self._amg_hierarchy,
                        self._schur_hierarchy,
                        self._schur_shape,
                    ) = cached_state
                else:
                    self._lu_factor = None
                    self._lu_precond = None
                    self._lu_shape = None
                    self._amg_precond = None
                    self._amg_shape = None
                    self._amg_hierarchy = None
                    self._schur_hierarchy = None
                    self._schur_shape = None
                prev_precond = (self._lu_factor, self._amg_hierarchy, self._schur_hierarchy)
                c_over_dt = cap_vec / dt_step
                step_temp_c = (
                    self.ambient_temp_c
                    + delta_t[: self.n_grid].reshape((self.n_layers, self.ny, self.nx))
                )
                sc_k, port_p_k, j_k = _eval_power_at(t_next, step_temp_c)
                is_final = k == n_pts - 1
                keep_snap = snap_step_set is not None and k in snap_step_set
                step_res = self.solve_with_joule(
                    joule_power_map_w=j_k,
                    rad_tol_c=rad_tol_c,
                    rad_max_iter=rad_max_iter,
                    top_n_hotspots=(
                        top_n_hotspots
                        if (is_final or keep_snap)
                        else 0
                    ),
                    _cap_over_dt=c_over_dt,
                    _prev_delta_t=delta_t,
                    _power_scale=sc_k,
                    _port_power_w=port_p_k,
                    _initial_delta_t_full=delta_t,
                )
                cur_precond = (self._lu_factor, self._amg_hierarchy, self._schur_hierarchy)
                has_precond = any(p is not None for p in cur_precond)
                if cur_precond != prev_precond and has_precond:
                    precond_builds += 1
                if has_precond:
                    precond_cache[dt_bucket] = (
                        self._lu_factor,
                        self._lu_precond,
                        self._lu_shape,
                        self._amg_precond,
                        self._amg_shape,
                        self._amg_hierarchy,
                        self._schur_hierarchy,
                        self._schur_shape,
                    )
                    precond_cache.move_to_end(dt_bucket)
                    while len(precond_cache) > max_precond_buckets:
                        precond_cache.popitem(last=False)
                elif dt_bucket in precond_cache:
                    del precond_cache[dt_bucket]
                delta_t = self._last_delta_t_flat.copy()
                peak_traj[k] = step_res.peak_temp_c
                mean_traj[k] = step_res.mean_temp_c
                power_traj[k] = step_res.total_power_w
                storage_traj[k] = step_res.storage_heat_w
                balance_err_traj[k] = step_res.heat_balance_error_w
                converged_traj[k] = bool(step_res.boundary_converged)
                for dr in step_res.device_results:
                    board_traj[dr.refdes][k] = dr.board_temp_c
                    dev_power_traj[dr.refdes][k] = dr.power_w
                    if dr.junction_temp_c is not None:
                        dev_traj[dr.refdes][k] = dr.junction_temp_c
                for s_name, s_res in step_res.solid_results.items():
                    solid_peak_traj[s_name][k] = s_res.peak_temp_c
                if keep_snap:
                    snapshots.append(step_res)
                    snapshot_times.append(t_next)
                last_res = step_res
        finally:
            precond_cache.clear()
            self._lu_factor, self._lu_precond, self._lu_shape = saved_lu
            self._amg_precond, self._amg_shape, self._amg_hierarchy = saved_amg
            self._schur_hierarchy, self._schur_shape = saved_schur
            self._last_delta_t_flat = saved_delta
            self._last_min_h_eff_w_per_m2k = saved_h

        assert last_res is not None
        peak_junc_map: dict[str, float] = {
            ref: float(np.max(arr)) for ref, arr in dev_traj.items()
        }
        peak_board_map: dict[str, float] = {
            ref: float(np.max(arr)) for ref, arr in board_traj.items()
        }
        worst_margin_map: dict[str, float | None] = {}
        t_reach_map: dict[str, float | None] = {}
        for junc in self.junction_specs:
            if junc.tj_max_c is not None:
                worst_margin_map[junc.refdes] = float(junc.tj_max_c - peak_junc_map[junc.refdes])
                t_reach_map[junc.refdes] = _first_crossing_time_s(
                    times_s, dev_traj[junc.refdes], junc.tj_max_c
                )
            else:
                worst_margin_map[junc.refdes] = None
                t_reach_map[junc.refdes] = None
        for surf in self.surface_specs:
            if surf.tj_max_c is not None:
                worst_margin_map[surf.refdes] = float(surf.tj_max_c - peak_board_map[surf.refdes])
                t_reach_map[surf.refdes] = _first_crossing_time_s(
                    times_s, board_traj[surf.refdes], surf.tj_max_c
                )
            else:
                worst_margin_map[surf.refdes] = None
                t_reach_map[surf.refdes] = None
        for _s_i, _g_i, rec in self._solid_group_ports:
            if rec.tj_max_c is not None:
                worst_margin_map[rec.refdes] = float(
                    rec.tj_max_c - peak_junc_map[rec.refdes]
                )
                t_reach_map[rec.refdes] = _first_crossing_time_s(
                    times_s, dev_traj[rec.refdes], rec.tj_max_c
                )
            else:
                worst_margin_map[rec.refdes] = None
                t_reach_map[rec.refdes] = None

        return TransientThermal25DResult(
            times_s=times_s,
            peak_temp_c=peak_traj,
            peak_temp_rise_c=peak_traj - self.ambient_temp_c,
            mean_temp_c=mean_traj,
            total_power_w=power_traj,
            device_junction_temps_c=dev_traj,
            device_board_temps_c=board_traj,
            solid_peak_temps_c=solid_peak_traj,
            total_heat_capacity_j_per_k=total_cap,
            final_result=last_res,
            snapshots=snapshots,
            storage_heat_w=storage_traj,
            heat_balance_error_w=balance_err_traj,
            boundary_converged=converged_traj,
            device_powers_w=dev_power_traj,
            snapshot_times_s=np.asarray(snapshot_times, dtype=np.float64),
            preconditioner_builds=precond_builds,
            device_peak_junction_temp_c=peak_junc_map,
            device_peak_board_temp_c=peak_board_map,
            device_worst_margin_c=worst_margin_map,
            device_t_reach_tj_max_s=t_reach_map,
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
    rad_max_iter: int = 24,
    initial_temp_c: np.ndarray | None = None,
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
    solids_3d: Sequence[ThermalSolid3DSpec] = (),
    air_gaps: Sequence[AirGapSpec] = (),
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    solid_3d_specs: Sequence[Solid3DThermalSpec] = (),
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    chassis_contacts: Sequence[ChassisContactSpec] = (),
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
    return model.solve_with_joule(
        joule_power_map_w=joule_power_map_w,
        initial_temp_c=initial_temp_c,
        rad_tol_c=rad_tol_c,
        rad_max_iter=rad_max_iter,
    )


def solve_transient_thermal_25d(
    layers: Sequence[ThermalLayerSpec],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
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
    heat_sources: Sequence[HeatSourceSpec] = (),
    thermal_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (),
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    initial_temp_c: np.ndarray | float | None = None,
    initial_junction_temp_c: Mapping[str, float] | float | None = None,
    rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
    junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
    use_default_junction_capacitance: bool = True,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 6,
    edge_clamps: Sequence[ThermalEdgeClamp] = (),
    board_area_fraction: np.ndarray | None = None,
    edge_perimeter_m: np.ndarray | None = None,
    board_sinks: Sequence[BoardHeatSinkSpec] = (),
    solids_3d: Sequence[ThermalSolid3DSpec] = (),
    air_gaps: Sequence[AirGapSpec] = (),
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    solid_3d_specs: Sequence[Solid3DThermalSpec] = (),
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    chassis_contacts: Sequence[ChassisContactSpec] = (),
    record_snapshots: bool = False,
    max_snapshots: int | None = None,
) -> TransientThermal25DResult:
    """Solve transient / pulsed 2.5D anisotropic PCB thermal FVM using Backward Euler."""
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
    return model.solve_transient(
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
    prev_peak_map: np.ndarray | None = None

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
        if prev_peak_map is None:
            prev_peak_map = temp_field.copy()
        curr_peak_map = th_res.peak_map_c if th_res.peak_map_c is not None else th_res.temperature_c
        raw_diff = max(
            float(np.max(np.abs(th_res.temperature_c - temp_field))),
            float(np.max(np.abs(curr_peak_map - prev_peak_map))),
        )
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

        diverging = is_electro_thermal_diverging(raw_diffs, peak_temps)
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

        if raw_diff <= tol_c and th_res.boundary_converged and heat_balance_ok(th_res):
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
            prev_peak_map = curr_peak_map.copy()
        else:
            temp_field = damping * th_res.temperature_c + (1.0 - damping) * temp_field
            prev_peak_map = damping * curr_peak_map + (1.0 - damping) * prev_peak_map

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
    """Fraction of each thermal cell covered by the union of physical copper."""
    return _rasterize_board_copper_fill(
        board, layer_names, x_coords_mm, y_coords_mm, dx_mm, dy_mm, solved_copper
    )


def board_thermal_domain(board: BoardGeometry) -> BaseGeometry | None:
    """Laminate in board coordinates, shared by flux and boundary integration."""
    domain = None
    if board.outline and len(board.outline.exterior_mm) >= 3:
        holes = [h for h in board.outline.cutouts_mm if len(h) >= 3]
        cand = Polygon(board.outline.exterior_mm, holes=holes)
        if not cand.is_valid:
            cand = extract_polygonal(cand)
        if not cand.is_empty and cand.area > 1.0e-6:
            domain = cand
    if domain is None:
        bbox = board.bounding_box_mm()
        if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            return None
        domain = shapely.box(*bbox)
    # A mounting hole may live in a footprint instead of the outline.
    # Difference with the union also handles drills already in cutouts.
    holes = []
    for pad in board.pads:
        if pad.plated or pad.is_conductive or pad.is_placeholder:
            continue
        if len(pad.drill_outline_mm) >= 3:
            holes.append(extract_polygonal(Polygon(pad.drill_outline_mm)))
        elif pad.drill_mm and pad.drill_mm > 0:
            holes.append(shapely.Point(pad.x_mm, pad.y_mm).buffer(pad.drill_mm / 2))
    return domain.difference(shapely.union_all(holes)) if holes else domain


def compute_board_outline_and_edge(
    board: BoardGeometry,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(board_area_fraction, edge_perimeter_m)` on `(ny, nx)` from `board.outline`."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    poly = board_thermal_domain(board)
    edge_mm = np.zeros((ny, nx), dtype=np.float64)

    if poly is None:
        a_board = np.ones((ny, nx), dtype=np.float64)
        edge_mm[:, 0] += dy_mm
        edge_mm[:, -1] += dy_mm
        edge_mm[0, :] += dx_mm
        edge_mm[-1, :] += dx_mm
    else:
        # Sub-pitch slots and sloping edges must conserve integrated top
        # and bottom cooling area as the mesh pitch or origin changes.
        a_board = _polygon_cell_areas(
            poly, x_coords_mm, y_coords_mm, dx_mm, dy_mm, perimeter_mm=edge_mm
        )
        a_board[a_board < 1e-12] = 0.0
        a_board[a_board > 1.0 - 1e-12] = 1.0
        if float(a_board.sum()) <= 0.0:
            raise ValueError("Thermal mesh does not overlap the board outline.")
        edge_mm[a_board == 0] = 0.0
    return a_board, 1.e-3 * edge_mm


def extract_board_thermal_vias(board: BoardGeometry) -> list[ThermalViaSpec]:
    """Extract all board vias + soldered through-hole component barrels as `ThermalViaSpec`s."""
    cu_layers = board.copper_layers()
    if len(cu_layers) < 2:
        return []
    top_name = cu_layers[0].name
    bot_name = cu_layers[-1].name
    layer_set = {layer.name for layer in cu_layers}

    out: list[ThermalViaSpec] = []
    tol = 0.05
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def _bucket(x: float, y: float) -> tuple[int, int]:
        return math.floor(x / tol), math.floor(y / tol)

    # Some board adapters emit a via for every through-hole footprint
    # entity. Only a terminal drilled for a soldered lead gets the default
    # solder fill. Library vias keep their actual fill and copper barrel.
    pad_drills = {
        (pad.x_mm, pad.y_mm): pad
        for pad in board.pads
        if pad.is_conductive and pad.plated and pad.drill_mm > 0
    }
    for v in board.vias:
        if not math.isfinite(v.drill_mm) or v.drill_mm <= 0.0:
            continue
        if v.start_layer not in layer_set or v.end_layer not in layer_set:
            continue
        pad = pad_drills.get((v.x_mm, v.y_mm)) if v.is_tht_pad else None
        soldered = v.is_tht_pad and not (pad is not None and pad.is_footprint_via)
        fill_k = float(v.fill_k_w_per_mk) or (55.0 if soldered else 0.0)
        out.append(
            ThermalViaSpec(
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                drill_mm=float(v.drill_mm),
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                plating_m=float(v.plating_m),
                fill_k_w_per_mk=fill_k,
                drill_outline_mm=pad.drill_outline_mm if pad is not None else (),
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
                fill_k_w_per_mk=55.0 if pad.refdes and not pad.is_footprint_via else 0.0,
                drill_outline_mm=pad.drill_outline_mm,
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
    layer_set = {layer.name for layer in cu_layers}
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


def _resolve_secondary_rail_terminals(
    board: BoardGeometry,
    sec_net: str,
    primary_source_refs: Sequence[str],
    primary_sink_refs: Sequence[str],
    intent: PowerIntent | None,
) -> tuple[list[str], list[str], float, Mapping[str, float] | None]:
    """Resolve (source_refs, sink_refs, v_source, sink_weights) for a secondary coupled net."""
    if intent is not None:
        r_sec = intent.get_rail(sec_net)
        if r_sec is not None and r_sec.source_refs and r_sec.load_refs:
            weights: Mapping[str, float] | None = r_sec.sink_weights or None
            if weights is None and r_sec.sink_currents:
                s_tot = sum(max(float(v), 0.0) for v in r_sec.sink_currents.values())
                if s_tot > 0.0:
                    weights = {
                        k: max(float(v), 0.0) / s_tot for k, v in r_sec.sink_currents.items()
                    }
            v_nom = float(r_sec.nominal_voltage_v) if r_sec.nominal_voltage_v else 3.3
            return list(r_sec.source_refs), list(r_sec.load_refs), v_nom, weights

    net_refs_ordered: list[str] = []
    seen_refs: set[str] = set()
    for pad in board.pads:
        if pad.is_conductive and pad.refdes and pad.net == sec_net and pad.refdes not in seen_refs:
            seen_refs.add(pad.refdes)
            net_refs_ordered.append(pad.refdes)

    net_info = board.nets.get(sec_net)
    is_gnd = (net_info is not None and net_info.is_ground) or is_ground_net_name(sec_net)
    if is_gnd and primary_source_refs and primary_sink_refs:
        g_src = [r for r in primary_source_refs if r in seen_refs]
        g_snk = [r for r in primary_sink_refs if r in seen_refs and r not in g_src]
        if g_src and g_snk:
            return g_src, g_snk, 0.0, None

    try:
        from eprjphys.core.intent import draft_power_intent_from_board

        draft = draft_power_intent_from_board(board)
        r_draft = draft.get_rail(sec_net)
        if r_draft is not None and r_draft.source_refs and r_draft.load_refs:
            v_nom = float(r_draft.nominal_voltage_v) if r_draft.nominal_voltage_v else 3.3
            return list(r_draft.source_refs), list(r_draft.load_refs), v_nom, None
    except Exception:
        pass

    if len(net_refs_ordered) >= 2:
        src_cands = [
            r for r in net_refs_ordered if _CONN_REF_RE.match(r) or _USB_REF_RE.match(r)
        ]
        if src_cands and len(src_cands) < len(net_refs_ordered):
            snk_cands = [r for r in net_refs_ordered if r not in set(src_cands)]
            return src_cands, snk_cands, (0.0 if is_gnd else 3.3), None
        return [net_refs_ordered[0]], net_refs_ordered[1:], (0.0 if is_gnd else 3.3), None

    raise ValueError(
        f"Cannot resolve distinct source and sink component pads for extra rail {sec_net!r}."
    )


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
    extra_rail_currents_a: Mapping[str, float] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    include_board_outline: bool = True,
    edge_cooling: bool | None = None,
    include_tht_vias: bool = True,
    include_connector_sinks: bool = True,
    connector_cooling: bool | None = None,
    connector_conductance_w_per_k: Mapping[str, float] | None = None,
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
        and hasattr(discretization, "get_or_build_thermal_model")
    )

    if discretization is not None:
        # Validate the actual lattice for both native cut cells and regular
        # grids. The thermal foil is board-wide, independent of the DC rail.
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

    base_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (
        extract_board_thermal_vias(board) if include_tht_vias else board.vias
    )
    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(base_vias) + list(
        extra_thermal_vias
    )
    z_map = board_layer_z_positions_mm(
        board, default_board_thickness_mm=default_board_thickness_mm
    )
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in all_heat_sources))

    th_env = getattr(intent, "thermal_env", None) if intent is not None else None
    eff_edge_cooling = (
        bool(edge_cooling)
        if edge_cooling is not None
        else (
            bool(getattr(th_env, "edge_cooling", True))
            if (th_env is not None and getattr(th_env, "edge_cooling", None) is not None)
            else True
        )
    )
    eff_conn_cooling = (
        bool(connector_cooling)
        if connector_cooling is not None
        else (
            bool(getattr(th_env, "connector_cooling", include_connector_sinks))
            if (
                th_env is not None
                and getattr(th_env, "connector_cooling", None) is not None
                and include_connector_sinks
            )
            else bool(include_connector_sinks)
        )
    )
    eff_conn_cond = (
        connector_conductance_w_per_k
        if connector_conductance_w_per_k is not None
        else (getattr(th_env, "connector_conductance_w_per_k", None) if th_env is not None else None)
    )

    board_area_frac: np.ndarray | None = None
    raw_edge_perim_m: np.ndarray | None = None
    edge_perim_m: np.ndarray | None = None
    if include_board_outline:
        board_area_frac, raw_edge_perim_m = compute_board_outline_and_edge(
            board,
            ir_cold.x_coords_mm,
            ir_cold.y_coords_mm,
            ir_cold.dx_mm,
            ir_cold.dy_mm,
        )
        if eff_edge_cooling:
            edge_perim_m = raw_edge_perim_m

    board_sinks: list[BoardHeatSinkSpec] = []
    if eff_conn_cooling:
        board_sinks = extract_board_end_heat_sinks(board)
        if eff_conn_cond:
            totals_by_ref: dict[str, float] = {}
            for sk in board_sinks:
                r_key = sk.name.split(".", 1)[0]
                totals_by_ref[r_key] = totals_by_ref.get(r_key, 0.0) + sk.conductance_w_per_k
            unknown_refs = set(eff_conn_cond) - set(totals_by_ref)
            if unknown_refs:
                raise ValueError(
                    f"Unknown connector heat sink refdes: {sorted(unknown_refs)!r}."
                )
            scaled_sinks: list[BoardHeatSinkSpec] = []
            for sk in board_sinks:
                r_key = sk.name.split(".", 1)[0]
                if r_key in eff_conn_cond:
                    g_target = float(eff_conn_cond[r_key])
                    if not math.isfinite(g_target) or g_target < 0.0:
                        raise ValueError(
                            f"connector_conductance_w_per_k[{r_key!r}] must be non-negative finite."
                        )
                    tot_r = totals_by_ref[r_key]
                    if g_target > 0.0 and tot_r > 0.0:
                        scaled_sinks.append(
                            replace(
                                sk,
                                conductance_w_per_k=sk.conductance_w_per_k * g_target / tot_r,
                            )
                        )
                else:
                    scaled_sinks.append(sk)
            board_sinks = scaled_sinks

    if materials is not None:
        eff_mats = materials = materials.with_coatings(board)
    elif th_env is not None:
        b_area_m2 = (
            float(board_area_frac.sum()) * mm_to_m(ir_cold.dx_mm) * mm_to_m(ir_cold.dy_mm)
            if board_area_frac is not None
            else None
        )
        b_perim_m = (
            float(raw_edge_perim_m.sum())
            if (raw_edge_perim_m is not None and float(raw_edge_perim_m.sum()) > 0.0)
            else None
        )
        eff_mats = materials = build_thermal_material_props(
            board=board,
            ambient_temp_c=ambient_temp_c,
            convection=getattr(th_env, "convection", "horizontal") or "horizontal",
            airflow_m_per_s=getattr(th_env, "airflow_m_per_s", None),
            airflow_side=getattr(th_env, "airflow_side", "both") or "both",
            airflow_char_length_mm=getattr(th_env, "airflow_char_length_mm", None),
            h_conv_top_w_per_m2k=getattr(th_env, "h_conv_top_w_per_m2k", None),
            h_conv_bottom_w_per_m2k=getattr(th_env, "h_conv_bottom_w_per_m2k", None),
            radiation=bool(getattr(th_env, "radiation", True)),
            emissivity=float(getattr(th_env, "emissivity", 0.85)),
            radiation_sink_temp_c=getattr(th_env, "radiation_sink_temp_c", None),
            edge_clamps=parse_edge_clamp_specs(getattr(th_env, "edge_clamps", None)),
            small_board_convection=bool(getattr(th_env, "small_board_convection", True)),
            edge_cooling=eff_edge_cooling,
            board_area_m2=b_area_m2,
            board_perimeter_m=b_perim_m,
        )
    else:
        eff_mats = materials = default_thermal_material_props().with_coatings(board)
    chassis_contacts = (
        parse_chassis_contact_specs(getattr(th_env, "chassis_contacts", None))
        if th_env is not None
        else ()
    )

    if (
        include_board_outline
        and not eff_edge_cooling
        and eff_mats.convection_char_length_m is None
        and eff_mats.convection_orientation != "vertical"
        and board_area_frac is not None
        and raw_edge_perim_m is not None
        and float(raw_edge_perim_m.sum()) > 1.0e-6
    ):
        eff_mats = materials = replace(
            eff_mats,
            convection_char_length_m=max(
                float(board_area_frac.sum())
                * mm_to_m(ir_cold.dx_mm)
                * mm_to_m(ir_cold.dy_mm)
                / float(raw_edge_perim_m.sum()),
                1.0e-4,
            ),
        )

    layer_k_map = _extract_stackup_layer_thermal_k(board, ir_cold.layer_names, eff_mats)

    extra_ir_models: dict[str, CachedDCIRModel] = {}
    return_net = None
    if include_loop_gnd:
        from eprjphys.solvers.loop_ir import build_return_model

        path, ground = build_return_model(
            board, net, ir_cold, gnd_net=gnd_net, intent=intent,
            sources=sources, sinks=sinks, source_refs=eff_source_refs, sink_refs=eff_sink_refs,
            v_source=v_source, total_current_a=eff_total_current,
            sink_currents=eff_sink_currents, sink_weights=eff_sink_weights,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells, solver=solver,
        )
        return_net = path.net
        extra_ir_models[return_net] = ground
    extra_rail_specs: dict[str, tuple[list[str], list[str], float, Mapping[str, float] | None, float]] = {}
    if extra_rail_currents_a:
        for sec_net_raw, sec_amps_raw in extra_rail_currents_a.items():
            sec_net = str(sec_net_raw)
            if sec_net == net:
                raise ValueError(
                    f"Primary net {net!r} cannot also be passed in extra_rail_currents_a."
                )
            sec_amps = float(sec_amps_raw)
            if not math.isfinite(sec_amps) or sec_amps < 0.0:
                raise ValueError(
                    f"extra_rail_currents_a[{sec_net!r}] must be non-negative finite."
                )
            if sec_amps == 0.0:
                continue
            if sec_net == return_net:
                raise ValueError("The coupled return net must not be counted as an extra rail.")
            s_srcs, s_snks, s_v, s_w = _resolve_secondary_rail_terminals(
                board, sec_net, eff_source_refs, eff_sink_refs, intent
            )
            if use_cache:
                sec_model = CachedDCIRModel.from_board(
                    board=board,
                    net=sec_net,
                    discretization=discretization,
                    source_refs=s_srcs,
                    sink_refs=s_snks,
                    v_source=s_v,
                    total_current_a=sec_amps,
                    sink_weights=s_w,
                    dx_mm=ir_cold.dx_mm,
                    dy_mm=ir_cold.dy_mm,
                    bounds_mm=grid_bounds if discretization is None else None,
                    default_board_thickness_mm=default_board_thickness_mm,
                    top_n_hotspots=top_n_hotspots,
                    max_grid_cells=max_grid_cells,
                    auto_coarsen=False,
                    solver=solver,
                    ignore_disconnected_sinks=True,
                    use_cut_cells=not uncached_deep_stack,
                )
                extra_ir_models[sec_net] = sec_model
            else:
                extra_rail_specs[sec_net] = (s_srcs, s_snks, s_v, s_w, sec_amps)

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
            board_area_fraction=board_area_frac,
            edge_perimeter_m=edge_perim_m,
            board_sinks=board_sinks,
            chassis_contacts=chassis_contacts,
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
                    tuple(c.layers) if c.layers is not None else None,
                )
                for c in eff_mats.edge_clamps
            ),
        )
        chassis_contacts_key = tuple(
            (
                str(c.name),
                _contact_region_cache_key(c.region),
                float(c.sink_temp_c),
                c.layer,
                tuple(c.layers) if c.layers is not None else None,
                float(c.r_tim_m2k_per_w) if c.r_tim_m2k_per_w is not None else None,
                float(c.conductance_w_per_k) if c.conductance_w_per_k is not None else None,
            )
            for c in chassis_contacts
        )
        # The cache belongs to the immutable board snapshot. Only share a
        # factorization on exactly matching axes, sources and Robin contacts.
        # Mutable masks/lists are valid inputs but have no stable cache key.
        th_cache_key = (
            ir_cold.layer_names,
            tuple(ir_cold.layer_thicknesses_m),
            tuple(ir_cold.layer_z_mm),
            float(ir_cold.dx_mm),
            float(ir_cold.dy_mm),
            ir_cold.x_coords_mm.tobytes(),
            ir_cold.y_coords_mm.tobytes(),
            float(ambient_temp_c),
            float(default_board_thickness_mm),
            bool(include_board_outline),
            bool(eff_edge_cooling),
            bool(include_tht_vias),
            tuple(board_sinks),
            chassis_contacts_key,
            mats_key,
            tuple(all_heat_sources),
            tuple(_coerce_thermal_via(v) for v in extra_thermal_vias),
            str(solver),
            max_grid_cells,
        )
        try:
            hash(th_cache_key)
        except TypeError:
            th_model = _build_th_model()
        else:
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
    last_extra_ir: dict[str, DcIr25DResult] = {}
    last_joule_map_w: np.ndarray = ir_cold.joule_power_map_w
    last_joule_w: float = ir_cold.joule_power_w
    last_th: Thermal25DResult | None = None
    last_h_min: float | None = None

    def fresh_rail(which, kwargs):
        return CachedDCIRModel.from_board(
            board, which, discretization=discretization, dx_mm=ir_cold.dx_mm, dy_mm=ir_cold.dy_mm,
            bounds_mm=grid_bounds if discretization is None else None,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells, solver=solver, **kwargs)

    # Only a physical split board needs geometry-aware transfer without caching.
    uncached_split = False
    if not use_cache:
        temp_model = _build_th_model()
        uncached_split = bool(len(temp_model.sec_all_nodes))
        if uncached_split:
            th_model = temp_model
        del temp_model

    def bindings():
        return {key: th_model.bind_rail_fragments(m)
                for key, m in [(net, ir_model), *extra_ir_models.items()]
                if th_model is not None and m is not None and len(th_model.sec_all_nodes)}

    fragments = bindings()
    fragment_c = next_fragment_c = None

    for step in range(1, max_iter + 1):
        check_solver_cancelled()
        if uncached_split:
            if step > 1:
                th_model = _build_th_model()
            ir_model = fresh_rail(net, dict(
                sources=sources, sinks=sinks, source_refs=eff_source_refs, sink_refs=eff_sink_refs,
                total_current_a=eff_total_current, sink_currents=eff_sink_currents,
                sink_weights=eff_sink_weights, v_source=v_source,
                ignore_disconnected_sinks=ignore_disconnected_sinks))
            for key, (srcs, snks, volts, weights, amps) in extra_rail_specs.items():
                extra_ir_models[key] = fresh_rail(key, dict(
                    source_refs=srcs, sink_refs=snks, v_source=volts, total_current_a=amps,
                    sink_weights=weights, ignore_disconnected_sinks=True))
            fragments = bindings()
        active_models = {key: f.at_temperature(fragment_c) for key, f in fragments.items()}
        if step == 1:
            ir_res = ir_cold
        elif ir_model is not None:
            ir_res = active_models.get(net, ir_model).solve_with_temperature(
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

        extra_ir_step: dict[str, DcIr25DResult] = {}
        if extra_ir_models or extra_rail_specs:
            combined_joule_map_w = ir_res.joule_power_map_w.copy()
            combined_joule_w = float(ir_res.joule_power_w)
            for s_net, s_mod in extra_ir_models.items():
                is_return = s_net == return_net
                s_res = active_models.get(s_net, s_mod).solve_with_temperature(
                    temp_c=temp_field,
                    coupled_roi=coupled_roi if is_return else None,
                    contact_calibration=contact_calibration if is_return else None,
                )
                extra_ir_step[s_net] = s_res
                combined_joule_map_w += s_res.joule_power_map_w
                combined_joule_w += float(s_res.joule_power_w)
            for s_net, (s_srcs, s_snks, s_v, s_w, s_amps) in extra_rail_specs.items():
                if s_net in extra_ir_models:
                    continue
                s_res = solve_dc_ir_from_board(
                    discretization=discretization,
                    board=board,
                    net=s_net,
                    source_refs=s_srcs,
                    sink_refs=s_snks,
                    v_source=s_v,
                    total_current_a=s_amps,
                    sink_weights=s_w,
                    dx_mm=ir_cold.dx_mm,
                    dy_mm=ir_cold.dy_mm,
                    bounds_mm=grid_bounds if discretization is None else None,
                    temp_c=temp_field,
                    default_board_thickness_mm=default_board_thickness_mm,
                    top_n_hotspots=top_n_hotspots,
                    max_grid_cells=max_grid_cells,
                    auto_coarsen=False,
                    solver=solver,
                    ignore_disconnected_sinks=True,
                )
                extra_ir_step[s_net] = s_res
                combined_joule_map_w += s_res.joule_power_map_w
                combined_joule_w += float(s_res.joule_power_w)
        else:
            combined_joule_map_w = ir_res.joule_power_map_w
            combined_joule_w = float(ir_res.joule_power_w)

        fragment_w = None
        for key, f in fragments.items():
            watts = f.losses(active_models[key], ir_res if key == net else extra_ir_step[key], temp_field)
            if watts is not None:
                fragment_w = watts if fragment_w is None else fragment_w + watts

        def _run_th_solve(
            _th_model=th_model,
            _combined_joule_map_w=combined_joule_map_w,
            _temp_field=temp_field,
            _fragment_w=fragment_w,
        ) -> Thermal25DResult:
            nonlocal last_h_min, next_fragment_c
            assert _th_model is not None
            solved = _th_model.solve_with_joule(
                joule_power_map_w=_combined_joule_map_w,
                initial_temp_c=_temp_field,
                _fragment_w=_fragment_w,
                rad_max_iter=8,
                top_n_hotspots=top_n_hotspots,
            )
            # Read under the same lock. Another rail may use this model
            # before the next iteration of the current electro-thermal solve.
            last_h_min = _th_model._last_min_h_eff_w_per_m2k
            next_fragment_c = ambient_temp_c + _th_model._last_delta_t_flat[_th_model.sec_all_nodes]
            return solved

        skip_th_solve = False
        if th_model is not None:
            # Exact M-matrix monotone upper bound on large grids: when temperature-induced Joule
            # power perturbation |dP_i| <= eta * P_prev_i everywhere (and no fixed edge clamps),
            # ||T_new - T_prev||_inf <= eta * peak_temp_rise_c_prev is guaranteed mathematically.
            if (
                step >= 2
                and last_th is not None
                and last_th.boundary_converged
                and not include_loop_gnd
                and not len(th_model.sec_all_nodes)
                and th_model.n_grid >= 50_000
                and not eff_mats.edge_clamps
                and not any(float(c.sink_temp_c) != float(ambient_temp_c) for c in chassis_contacts)
                and (
                    eff_mats.radiation_sink_temp_c is None
                    or float(eff_mats.radiation_sink_temp_c) == float(ambient_temp_c)
                )
                # The raster power bound assumes source and Joule watts share a node.
                and all(np.array_equal(s.cell_ids, s.contact_nodes) for s in th_model.surface_specs)
                and last_th.peak_temp_rise_c >= 0.0
            ):
                prev_tot_p = th_model.device_power_map_w + last_joule_map_w
                dp_abs = np.abs(combined_joule_map_w - last_joule_map_w)
                max_prev_p = float(np.max(prev_tot_p, initial=0.0))
                major = (prev_tot_p > max(1e-30, 1e-9 * max_prev_p)) & (dp_abs > 0.0)
                minor_q = float(np.sum(dp_abs[~major]))
                eta = (
                    float(np.max(dp_abs[major] / prev_tot_p[major]))
                    if np.any(major)
                    else 0.0
                )
                # Use the actual minimum solved effective surface film coefficient (never static defaults).
                active_h_min = last_h_min
                if active_h_min is None:
                    active_h_min = min(
                        max(last_th.mean_h_conv_top_w_per_m2k, 0.1),
                        max(last_th.mean_h_conv_bottom_w_per_m2k, 0.1),
                    )
                h_min = max(float(active_h_min), 0.1)
                if th_model.board_area_fraction is not None:
                    minor_mask = ~major & (dp_abs > 0.0)
                    frac_3d = np.broadcast_to(th_model.board_area_fraction[None, :, :], dp_abs.shape)
                    nz_fracs = frac_3d[minor_mask & (frac_3d > 0.0)]
                    min_area_frac = max(float(np.min(nz_fracs)), 1.0e-3) if nz_fracs.size else 1.0
                else:
                    min_area_frac = 1.0
                eff_cell_area_m2 = th_model.cell_area_m2 * min_area_frac
                r_1d_max = (
                    mm_to_m(max(default_board_thickness_mm, 0.1))
                    / (max(eff_mats.k_fr4_z_w_per_mk, 0.05) * eff_cell_area_m2)
                    + 1.0 / (h_min * eff_cell_area_m2)
                )
                if eta * last_th.peak_temp_rise_c + minor_q * r_1d_max <= 0.25 * tol_c:
                    # Refresh power_map_w, total_power_w, and heat_balance_error_w so th_res is never stale.
                    new_pmap = last_th.power_map_w + (combined_joule_map_w - last_joule_map_w)
                    new_tot_p = last_th.total_power_w + (combined_joule_w - last_joule_w)
                    new_err = abs(
                        last_th.ambient_heat_w + sum(last_th.clamp_heat_w) - new_tot_p
                    )
                    if new_err <= max(1.0e-6, 1.0e-4 * max(new_tot_p, 1.0)):
                        th_res = replace(
                            last_th,
                            power_map_w=new_pmap,
                            total_power_w=new_tot_p,
                            heat_balance_error_w=new_err,
                        )
                        skip_th_solve = True
            if not skip_th_solve:
                if th_solve_lock is None:
                    th_res = _run_th_solve()
                else:
                    with th_solve_lock:
                        th_res = _run_th_solve()
        else:
            th_res = solve_thermal_25d(
                layers=th_layers,
                x_coords_mm=ir_res.x_coords_mm,
                y_coords_mm=ir_res.y_coords_mm,
                dx_mm=ir_res.dx_mm,
                dy_mm=ir_res.dy_mm,
                joule_power_map_w=combined_joule_map_w,
                heat_sources=all_heat_sources,
                thermal_vias=all_thermal_vias,
                ambient_temp_c=ambient_temp_c,
                materials=materials,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                solver=solver,
                initial_temp_c=temp_field,
                board_area_fraction=board_area_frac,
                edge_perimeter_m=edge_perim_m,
                board_sinks=board_sinks,
            )

        last_ir = ir_res
        last_extra_ir = extra_ir_step
        if return_net is not None:
            th_res.ground_joule_power_w = extra_ir_step[return_net].joule_power_w
            th_res.return_net = return_net
            th_res.return_notes = tuple(path.notes)
        last_joule_map_w = combined_joule_map_w
        last_joule_w = combined_joule_w
        last_th = th_res
        raw_diff = float(np.max(np.abs(th_res.temperature_c - temp_field)))
        if next_fragment_c is not None and len(next_fragment_c):
            old = ambient_temp_c if fragment_c is None else fragment_c
            raw_diff = max(raw_diff, float(np.max(abs(next_fragment_c-old))))
            fragment_c = next_fragment_c if step == 1 else damping*next_fragment_c + (1-damping)*old
        raw_diffs.append(raw_diff)
        peak_temps.append(th_res.peak_temp_c)
        _report_iteration(step, max_iter, raw_diff, tol_c)

        trace.append(
            ElectroThermalIteration(
                iteration=step,
                peak_temp_c=th_res.peak_temp_c,
                mean_temp_c=th_res.mean_temp_c,
                max_delta_t_c=raw_diff,
                joule_power_w=combined_joule_w,
                max_ir_drop_v=ir_res.max_ir_drop_v,
                ground_joule_power_w=th_res.ground_joule_power_w,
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
                joule_power_w=combined_joule_w,
                device_power_w=device_power_w,
                total_power_w=combined_joule_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
                cold_dc=cold_dc,
                extra_rail_ir_results=extra_ir_step,
                return_net=return_net,
            )

        if raw_diff <= tol_c and th_res.boundary_converged:
            _maybe_attach_roi(ir_res, th_res.temperature_c)
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=True,
                thermal_runaway_risk=False,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=combined_joule_w,
                device_power_w=device_power_w,
                total_power_w=combined_joule_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
                cold_dc=cold_dc,
                extra_rail_ir_results=extra_ir_step,
                return_net=return_net,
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
        joule_power_w=last_joule_w,
        device_power_w=device_power_w,
        total_power_w=last_joule_w + device_power_w,
        thermal_result=last_th,
        final_ir_result=last_ir,
        via_check=via_report,
        trace=trace,
        cold_dc=cold_dc,
        extra_rail_ir_results=last_extra_ir,
        return_net=return_net,
    )


_detect_epad_pad = detect_epad_pad
_extract_stackup_layer_thermal_k = extract_stackup_layer_thermal_k
