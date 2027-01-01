"""Physical constants and EDA-to-SI unit conversions."""

from __future__ import annotations

MM_TO_METERS: float = 1.0e-3
MIL_TO_MM: float = 0.0254
MM_TO_MIL: float = 1.0 / MIL_TO_MM
MIL_TO_METERS: float = MIL_TO_MM * MM_TO_METERS

# Standard IPC 1 oz/ft^2 copper weight thickness = 34.798 um (~1.37 mil).
# Distinguish this from ``NOMINAL_1OZ_COPPER_MM`` / ``NOMINAL_1OZ_COPPER_M`` (35.0 um),
# which represents JLCPCB nominal finished 1 oz copper foil thickness (0.58% thicker).
OZ_TO_METERS: float = 34.798e-6
NOMINAL_1OZ_COPPER_MM: float = 0.035
NOMINAL_1OZ_COPPER_M: float = 35.0e-6

# CODATA 2018 fundamental physical constants (SI).
EPS0: float = 8.8541878128e-12  # F / m (vacuum electric permittivity)
MU0: float = 1.25663706212e-6  # H / m (vacuum magnetic permeability)
STEFAN_BOLTZMANN: float = 5.670374419e-8  # W / (m^2 * K^4)
CELSIUS_TO_KELVIN: float = 273.15

# IEC 60028 standard annealed copper at 20 C.
CU_RHO_20C: float = 1.7241e-8  # Ohm * m
CU_SIGMA_20C: float = 1.0 / CU_RHO_20C  # S / m (~5.80013e7)
CU_ALPHA_20C: float = 0.00393  # 1 / K

# Copper and FR4 thermal / melting constants for transient pulse-heating screening.
CU_DENSITY_KG_PER_M3: float = 8960.0  # kg / m^3
CU_SPECIFIC_HEAT_J_PER_KGK: float = 385.0  # J / (kg * K)
CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K: float = 3.45e6  # J / (m^3 * K)
CU_MELTING_TEMP_C: float = 1084.62  # deg C
CU_LATENT_HEAT_FUSION_J_PER_KG: float = 205.0e3  # J / kg
CU_VOLUMETRIC_LATENT_HEAT_FUSION_J_PER_M3: float = (
    CU_DENSITY_KG_PER_M3 * CU_LATENT_HEAT_FUSION_J_PER_KG
)  # J / m^3 (~1.8368e9)
FR4_DEFAULT_TG_C: float = 135.0  # deg C (standard FR4 glass-transition temperature)
FR4_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K: float = 1.60e6  # J / (m^3 * K)


def mm_to_m(value_mm: float) -> float:
    """Convert millimeters to SI meters."""
    return float(value_mm) * MM_TO_METERS


def mil_to_mm(value_mil: float) -> float:
    """Convert mils (thousandths of an inch) to millimeters."""
    return float(value_mil) * MIL_TO_MM


def mil_to_m(value_mil: float) -> float:
    """Convert mils to SI meters."""
    return float(value_mil) * MIL_TO_METERS


def oz_to_m(weight_oz: float) -> float:
    """Convert copper weight in oz/ft^2 to thickness in SI meters."""
    if weight_oz <= 0:
        raise ValueError(f"Copper weight must be positive, got {weight_oz}")
    return float(weight_oz) * OZ_TO_METERS


# JLC EDA Pro on-disk PCB coordinates use 1 mil (0.0254 mm), whereas cached
# POURED copper fill contours use editor internal 10 mil (0.254 mm) units.
EPCB2_UNIT_MIL: float = 1.0
EPCB2_POURED_UNIT_MIL: float = 10.0


def epcb2_units_to_mm(value_raw: float, unit_mil: float = EPCB2_UNIT_MIL) -> float:
    """Convert raw .epcb2 / .epru PCB coordinate units (default 1 mil) to millimeters."""
    return float(value_raw) * unit_mil * MIL_TO_MM


def epcb2_poured_units_to_mm(
    value_raw: float, unit_mil: float = EPCB2_POURED_UNIT_MIL
) -> float:
    """Convert cached POURED contour coordinates (default 10 mil) to millimeters."""
    return float(value_raw) * unit_mil * MIL_TO_MM
