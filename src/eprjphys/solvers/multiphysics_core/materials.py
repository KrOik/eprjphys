"""Temperature-dependent SI material properties for PCB multiphysics solvers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C

ABSOLUTE_ZERO_C: float = -273.15

# IEC 60028 annealed copper validity range and thermophysical parameters (SI units).
CU_MIN_TEMP_C: float = -55.0
CU_MAX_TEMP_C: float = 250.0
CU_K_20C: float = 401.0  # W/(m*K) at 20 C (NIST/C11000 annealed copper)
CU_K_SLOPE_PER_K: float = -0.068  # W/(m*K^2)
CU_K_NOMINAL_385: float = 385.0  # W/(m*K) engineering template compatibility value
CU_RHO_CP_20C: float = 3.45e6  # J/(m^3*K)
CU_RHO_CP_ALPHA: float = 3.2e-4  # 1/K

# FR-4 anisotropic thermal conductivity and volumetric heat capacity (SI units).
FR4_K_XY: float = 0.8  # W/(m*K)
FR4_K_Z: float = 0.3  # W/(m*K)
FR4_RHO_CP: float = 1.60e6  # J/(m^3*K)

# Solder mask thermal defaults (SI units).
SOLDER_MASK_K: float = 0.25  # W/(m*K)
SOLDER_MASK_RHO_CP: float = 1.40e6  # J/(m^3*K)

InterfaceCategory = Literal["solder", "tim_pad", "tim_grease", "via_fill", "epoxy_plug"]


def _ensure_finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value}")
    return val


def validate_positive_finite(value: float, name: str = "value") -> float:
    """Validate that *value* is a finite strictly positive float."""
    val = _ensure_finite_float(value, name)
    if val <= 0.0:
        raise ValueError(f"{name} must be > 0, got {val}")
    return val


def validate_temperature_c(
    temp_c: float,
    *,
    min_c: float = ABSOLUTE_ZERO_C,
    max_c: float | None = None,
    name: str = "temp_c",
) -> float:
    """Validate physical temperature in degrees Celsius."""
    val = _ensure_finite_float(temp_c, name)
    if val <= ABSOLUTE_ZERO_C:
        raise ValueError(
            f"{name} must be above absolute zero ({ABSOLUTE_ZERO_C} C), got {val} C"
        )
    if val < min_c:
        raise ValueError(f"{name} must be >= {min_c} C, got {val} C")
    if max_c is not None and val > max_c:
        raise ValueError(f"{name} must be <= {max_c} C, got {val} C")
    return val


def _validate_copper_temp(temp_c: float, *, strict_domain: bool) -> float:
    if strict_domain:
        return validate_temperature_c(
            temp_c, min_c=CU_MIN_TEMP_C, max_c=CU_MAX_TEMP_C, name="temp_c"
        )
    return validate_temperature_c(temp_c, name="temp_c")


def copper_resistivity(temp_c: float = 20.0, *, strict_domain: bool = True) -> float:
    """Return IEC 60028 annealed copper electrical resistivity in Ohm*m."""
    t_c = _validate_copper_temp(temp_c, strict_domain=strict_domain)
    rho = CU_RHO_20C * (1.0 + CU_ALPHA_20C * (t_c - 20.0))
    return validate_positive_finite(rho, "copper_resistivity")


def copper_conductivity(temp_c: float = 20.0, *, strict_domain: bool = True) -> float:
    """Return IEC 60028 annealed copper electrical conductivity in S/m."""
    return 1.0 / copper_resistivity(temp_c, strict_domain=strict_domain)


def copper_thermal_conductivity(
    temp_c: float = 20.0,
    *,
    nominal_385: bool = False,
    strict_domain: bool = True,
) -> float:
    """Return copper thermal conductivity in W/(m*K).

    Defaults to temperature-dependent NIST/C11000 annealed copper (401.0 W/(m*K) at
    20 C, ~395.56 W/(m*K) at 100 C). Set ``nominal_385=True`` to return the
    385.0 W/(m*K) nominal engineering template value.
    """
    t_c = _validate_copper_temp(temp_c, strict_domain=strict_domain)
    if nominal_385:
        return CU_K_NOMINAL_385
    k = CU_K_20C + CU_K_SLOPE_PER_K * (t_c - 20.0)
    return validate_positive_finite(k, "copper_thermal_conductivity")


def copper_volumetric_heat_capacity(
    temp_c: float = 20.0,
    *,
    strict_domain: bool = True,
) -> float:
    """Return copper volumetric heat capacity (rho * c_p) in J/(m^3*K)."""
    t_c = _validate_copper_temp(temp_c, strict_domain=strict_domain)
    rho_cp = CU_RHO_CP_20C * (1.0 + CU_RHO_CP_ALPHA * (t_c - 20.0))
    return validate_positive_finite(rho_cp, "copper_volumetric_heat_capacity")


@dataclass(frozen=True, slots=True)
class AnisotropicThermalMaterial:
    """Orthotropic dielectric/substrate thermal material properties in SI units."""

    name: str
    k_xy_w_per_mk: float
    k_z_w_per_mk: float
    rho_cp_j_per_m3k: float
    basis: str = "nominal_assumed"
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Material name must be non-empty")
        validate_positive_finite(self.k_xy_w_per_mk, "k_xy_w_per_mk")
        validate_positive_finite(self.k_z_w_per_mk, "k_z_w_per_mk")
        validate_positive_finite(self.rho_cp_j_per_m3k, "rho_cp_j_per_m3k")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "k_xy_w_per_mk": float(self.k_xy_w_per_mk),
            "k_z_w_per_mk": float(self.k_z_w_per_mk),
            "rho_cp_j_per_m3k": float(self.rho_cp_j_per_m3k),
            "basis": self.basis,
            "notes": self.notes,
        }


def fr4_properties(
    *,
    k_xy: float = FR4_K_XY,
    k_z: float = FR4_K_Z,
    rho_cp: float = FR4_RHO_CP,
) -> AnisotropicThermalMaterial:
    """Return validated anisotropic FR-4 thermal properties in SI units."""
    return AnisotropicThermalMaterial(
        name="FR-4",
        k_xy_w_per_mk=validate_positive_finite(k_xy, "k_xy"),
        k_z_w_per_mk=validate_positive_finite(k_z, "k_z"),
        rho_cp_j_per_m3k=validate_positive_finite(rho_cp, "rho_cp"),
        basis="nominal_assumed",
        notes="Anisotropic woven-glass epoxy laminate (in-plane k_xy=0.8, through-plane k_z=0.3).",
    )


@dataclass(frozen=True, slots=True)
class InterfaceMaterial:
    """Bonding, TIM, and via-fill interface material properties in SI units."""

    material_id: str
    category: InterfaceCategory
    k_w_per_mk: float
    k_range_w_per_mk: tuple[float, float]
    rho_cp_j_per_m3k: float
    sigma_s_per_m: float = 0.0
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.material_id or not self.material_id.strip():
            raise ValueError("material_id must be non-empty")
        validate_positive_finite(self.k_w_per_mk, "k_w_per_mk")
        validate_positive_finite(self.rho_cp_j_per_m3k, "rho_cp_j_per_m3k")
        lo = validate_positive_finite(self.k_range_w_per_mk[0], "k_range_w_per_mk[0]")
        hi = validate_positive_finite(self.k_range_w_per_mk[1], "k_range_w_per_mk[1]")
        if lo > hi:
            raise ValueError(f"k_range_w_per_mk lower bound {lo} exceeds upper bound {hi}")
        sigma = _ensure_finite_float(self.sigma_s_per_m, "sigma_s_per_m")
        if sigma < 0.0:
            raise ValueError(f"sigma_s_per_m must be >= 0, got {sigma}")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "material_id": self.material_id,
            "category": self.category,
            "k_w_per_mk": float(self.k_w_per_mk),
            "k_range_w_per_mk": [float(self.k_range_w_per_mk[0]), float(self.k_range_w_per_mk[1])],
            "rho_cp_j_per_m3k": float(self.rho_cp_j_per_m3k),
            "sigma_s_per_m": float(self.sigma_s_per_m),
            "notes": self.notes,
        }


INTERFACE_MATERIALS: dict[str, InterfaceMaterial] = {
    "sac305_solder": InterfaceMaterial(
        material_id="sac305_solder",
        category="solder",
        k_w_per_mk=55.0,
        k_range_w_per_mk=(50.0, 58.0),
        rho_cp_j_per_m3k=1.72e6,
        sigma_s_per_m=7.7e6,
        notes="Sn96.5Ag3.0Cu0.5 lead-free solder alloy.",
    ),
    "snagcu_solder": InterfaceMaterial(
        material_id="snagcu_solder",
        category="solder",
        k_w_per_mk=54.0,
        k_range_w_per_mk=(50.0, 58.0),
        rho_cp_j_per_m3k=1.70e6,
        sigma_s_per_m=7.5e6,
        notes="General SnAgCu lead-free solder alloy.",
    ),
    "tim_pad_standard": InterfaceMaterial(
        material_id="tim_pad_standard",
        category="tim_pad",
        k_w_per_mk=2.5,
        k_range_w_per_mk=(1.0, 5.0),
        rho_cp_j_per_m3k=2.10e6,
        sigma_s_per_m=0.0,
        notes="Standard silicone thermal gap-filler pad.",
    ),
    "tim_pad_high_k": InterfaceMaterial(
        material_id="tim_pad_high_k",
        category="tim_pad",
        k_w_per_mk=6.0,
        k_range_w_per_mk=(4.0, 8.0),
        rho_cp_j_per_m3k=2.40e6,
        sigma_s_per_m=0.0,
        notes="High-conductivity elastomeric thermal interface pad.",
    ),
    "tim_grease": InterfaceMaterial(
        material_id="tim_grease",
        category="tim_grease",
        k_w_per_mk=4.0,
        k_range_w_per_mk=(1.0, 8.0),
        rho_cp_j_per_m3k=2.20e6,
        sigma_s_per_m=0.0,
        notes="Thermal interface grease / compound.",
    ),
    "conductive_via_fill": InterfaceMaterial(
        material_id="conductive_via_fill",
        category="via_fill",
        k_w_per_mk=12.0,
        k_range_w_per_mk=(5.0, 30.0),
        rho_cp_j_per_m3k=2.50e6,
        sigma_s_per_m=1.0e6,
        notes="Metal-loaded conductive via-fill paste.",
    ),
    "epoxy_via_plug": InterfaceMaterial(
        material_id="epoxy_via_plug",
        category="epoxy_plug",
        k_w_per_mk=0.35,
        k_range_w_per_mk=(0.2, 0.8),
        rho_cp_j_per_m3k=1.60e6,
        sigma_s_per_m=0.0,
        notes="Non-conductive resin/epoxy via-plugging compound.",
    ),
}


def get_interface_material(material_id: str) -> InterfaceMaterial:
    """Look up a standard interface material by ID."""
    key = material_id.strip().lower()
    if key not in INTERFACE_MATERIALS:
        available = ", ".join(sorted(INTERFACE_MATERIALS))
        raise ValueError(
            f"Unknown interface material {material_id!r}; expected one of: {available}"
        )
    return INTERFACE_MATERIALS[key]


def silicon_thermal_conductivity(temp_c: float) -> float:
    """Return single-crystal silicon thermal conductivity [W/(m*K)] for -55..250 C.

    Follows the standard power-law model ``k(T) = 148 * (300 / T_K)^1.3``.
    """
    t_c = validate_temperature_c(temp_c, min_c=CU_MIN_TEMP_C, max_c=CU_MAX_TEMP_C)
    t_k = t_c - ABSOLUTE_ZERO_C
    return float(148.0 * ((300.0 / t_k) ** 1.3))


def aluminum_6061_thermal_conductivity(temp_c: float) -> float:
    """Return Al-6061 heatsink thermal conductivity [W/(m*K)] for -55..250 C."""
    t_c = validate_temperature_c(temp_c, min_c=CU_MIN_TEMP_C, max_c=CU_MAX_TEMP_C)
    return float(167.0 + 0.08 * (t_c - 20.0))


def copper_skin_depth_m(freq_hz: float, temp_c: float = 20.0) -> float:
    """Return electromagnetic skin depth [m] in copper at frequency *freq_hz*."""
    f = validate_positive_finite(freq_hz, "freq_hz")
    t_c = validate_temperature_c(temp_c, min_c=CU_MIN_TEMP_C, max_c=CU_MAX_TEMP_C)
    mu0 = 4.0e-7 * math.pi
    sigma = 1.0 / (CU_RHO_20C * (1.0 + CU_ALPHA_20C * (t_c - 20.0)))
    return float(1.0 / math.sqrt(math.pi * f * mu0 * sigma))
