"""Physical constants and EDA-to-SI unit conversions."""

from __future__ import annotations

MM_TO_METERS: float = 1.0e-3
MIL_TO_MM: float = 0.0254
MIL_TO_METERS: float = MIL_TO_MM * MM_TO_METERS

# Standard 1 oz/ft^2 copper weight thickness = 34.798 um (~1.37 mil).
OZ_TO_METERS: float = 34.798e-6

# IEC 60028 standard annealed copper at 20 C.
CU_RHO_20C: float = 1.7241e-8  # Ohm * m
CU_ALPHA_20C: float = 0.00393  # 1 / K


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


def epcb2_units_to_mm(value_raw: float, unit_mil: float = 10.0) -> float:
    """Convert raw .epcb2 coordinate units (default 10 mil) to millimeters."""
    return float(value_raw) * unit_mil * MIL_TO_MM
