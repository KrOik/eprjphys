"""Material properties, boundary specs, interconnect resistance helpers, and thermal result dataclasses."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np

from eprjphys.core.ir import BoardGeometry, ThermalEdgeClamp
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.stackup_presets import (
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
)
from eprjphys.core.units import (
    STEFAN_BOLTZMANN as STEFAN_BOLTZMANN,
)
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.dc_ir_25d import DcIr25DResult
from eprjphys.solvers.thermal_3d_voxel import Solid3DThermalResult
from eprjphys.solvers.via_check import ViaCheckReport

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
