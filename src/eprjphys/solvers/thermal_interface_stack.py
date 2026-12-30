"""Multi-layer package-to-heatsink TIM thermal stack & Lee-Song-Au-Moran spreading solver.

Computes exact 1D series thermal resistance across arbitrary interface stacks
(die attach, solder with void fraction, PCB, TIM pad/grease, heatsink base) plus
closed-form Lee-Song-Au-Moran (1995) constriction/spreading resistance into a larger
spreader plate and forced-air heatsink fin convection. Identifies the dominant
thermal bottleneck and computes per-layer temperature drops.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class ThermalLayer:
    """Single planar layer inside a package-to-heatsink thermal stack."""

    name: str
    thickness_mm: float
    k_w_mk: float
    area_mm2: float
    void_fraction: float = 0.0
    contact_r_m2k_w: float = 0.0

    def __post_init__(self) -> None:
        validate_positive_finite(self.thickness_mm, f"{self.name}.thickness_mm")
        validate_positive_finite(self.k_w_mk, f"{self.name}.k_w_mk")
        validate_positive_finite(self.area_mm2, f"{self.name}.area_mm2")
        if not (0.0 <= self.void_fraction < 0.90):
            raise ValueError(f"{self.name}.void_fraction must be in [0, 0.90)")
        if not (math.isfinite(self.contact_r_m2k_w) and self.contact_r_m2k_w >= 0.0):
            raise ValueError(f"{self.name}.contact_r_m2k_w must be finite and >= 0")

    def resistance_k_w(self) -> float:
        eff_area_m2 = (self.area_mm2 * 1.0e-6) * (1.0 - self.void_fraction)
        t_m = self.thickness_mm * 1.0e-3
        r_bulk = t_m / (self.k_w_mk * eff_area_m2)
        r_contact = self.contact_r_m2k_w / eff_area_m2
        return float(r_bulk + r_contact)


def lee_spreading_resistance_k_w(
    source_area_mm2: float,
    plate_area_mm2: float,
    plate_thickness_mm: float,
    k_plate_w_mk: float,
    h_sink_w_m2k: float,
) -> float:
    """Lee-Song-Au-Moran (1995) analytical constriction/spreading resistance (K/W)."""
    a_src = validate_positive_finite(source_area_mm2, "source_area_mm2") * 1.0e-6
    a_plt = validate_positive_finite(plate_area_mm2, "plate_area_mm2") * 1.0e-6
    t_m = validate_positive_finite(plate_thickness_mm, "plate_thickness_mm") * 1.0e-3
    k = validate_positive_finite(k_plate_w_mk, "k_plate_w_mk")
    h = validate_positive_finite(h_sink_w_m2k, "h_sink_w_m2k")

    if a_src >= a_plt:
        return 0.0
    a = math.sqrt(a_src / math.pi)
    b = math.sqrt(a_plt / math.pi)
    eps = a / b
    tau = t_m / b
    bi = h * b / k
    lam_c = math.pi + 1.0 / (eps * math.sqrt(math.pi))
    phi_c = (math.tanh(lam_c * tau) + lam_c / bi) / (1.0 + (lam_c / bi) * math.tanh(lam_c * tau))
    psi_avg = 0.5 * ((1.0 - eps) ** 1.5) * phi_c
    return float(max(0.0, psi_avg / (k * a * math.sqrt(math.pi))))


def evaluate_thermal_interface_stack(
    layers: Sequence[ThermalLayer],
    *,
    power_w: float,
    ambient_c: float = 25.0,
    heatsink_area_mm2: float = 2500.0,
    heatsink_base_mm: float = 3.0,
    heatsink_k_w_mk: float = 200.0,
    h_sink_w_m2k: float = 40.0,
    tj_max_c: float = 125.0,
) -> dict[str, Any]:
    """Compute exact stackup R_th breakdown, Lee spreading resistance, and bottleneck."""
    if not layers:
        raise ValueError("layers must be non-empty")
    p = validate_positive_finite(power_w, "power_w")
    r_rows: list[dict[str, Any]] = []
    r_1d_sum = 0.0
    for lay in layers:
        r_i = lay.resistance_k_w()
        r_1d_sum += r_i
        r_rows.append(
            {
                "name": lay.name,
                "r_k_w": r_i,
                "delta_t_k": r_i * p,
            }
        )

    last_area = layers[-1].area_mm2
    r_spread = lee_spreading_resistance_k_w(
        last_area, heatsink_area_mm2, heatsink_base_mm, heatsink_k_w_mk, h_sink_w_m2k
    )
    r_conv = 1.0 / (
        validate_positive_finite(h_sink_w_m2k, "h_sink_w_m2k") * heatsink_area_mm2 * 1.0e-6
    )
    r_rows.append({"name": "heatsink_spreading", "r_k_w": r_spread, "delta_t_k": r_spread * p})
    r_rows.append({"name": "heatsink_convection", "r_k_w": r_conv, "delta_t_k": r_conv * p})

    r_total = r_1d_sum + r_spread + r_conv
    for row in r_rows:
        row["share_pct"] = row["r_k_w"] / max(r_total, 1.0e-30) * 100.0

    bottleneck = max(r_rows, key=lambda r: r["r_k_w"])
    t_junction_c = float(ambient_c) + p * r_total
    t_sink_base_c = float(ambient_c) + p * r_conv
    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "power_w": p,
        "ambient_c": float(ambient_c),
        "r_total_k_w": float(r_total),
        "r_spreading_k_w": float(r_spread),
        "r_convection_k_w": float(r_conv),
        "t_junction_c": t_junction_c,
        "t_sink_base_c": t_sink_base_c,
        "tj_max_c": float(tj_max_c),
        "margin_k": float(tj_max_c) - t_junction_c,
        "passed": bool(t_junction_c <= float(tj_max_c)),
        "bottleneck": bottleneck["name"],
        "breakdown": r_rows,
        "provenance": PhysicsProvenance(
            model_basis="analytical",
            governing_equation="1D_Series_Thermal_Stack_plus_Lee_1995_Spreading_Resistance",
            material_basis="user_override",
            validity_bounds=(
                f"n_layers={len(layers)}, heatsink_area_mm2={heatsink_area_mm2}",
                "Voiding modeled as effective cross-sectional area reduction (1 - void_fraction)",
            ),
            failure_conditions=(
                "Severe non-uniform die power maps or anisotropic TIM compression curves",
                "Radiation and natural-convection plume shadowing between adjacent fins",
            ),
            confidence_level="screen_only",
        ).to_dict(),
    }


def sweep_airflow_velocity(
    layers: Sequence[ThermalLayer],
    *,
    power_w: float,
    velocities_m_s: Sequence[float] = (0.0, 0.5, 1.0, 2.0, 4.0, 6.0),
    h_natural_w_m2k: float = 12.0,
    heatsink_area_mm2: float = 2500.0,
    ambient_c: float = 25.0,
    tj_max_c: float = 125.0,
) -> dict[str, Any]:
    """Sweep forced-air flow velocity using empirical h(v) = h_nat + 28 * sqrt(v)."""
    rows: list[dict[str, Any]] = []
    for v in velocities_m_s:
        v_val = max(0.0, float(v))
        h_eff = float(h_natural_w_m2k) + 28.0 * math.sqrt(v_val)
        res = evaluate_thermal_interface_stack(
            layers,
            power_w=power_w,
            ambient_c=ambient_c,
            heatsink_area_mm2=heatsink_area_mm2,
            h_sink_w_m2k=h_eff,
            tj_max_c=tj_max_c,
        )
        rows.append(
            {
                "velocity_m_s": v_val,
                "h_sink_w_m2k": h_eff,
                "r_total_k_w": res["r_total_k_w"],
                "t_junction_c": res["t_junction_c"],
                "passed": res["passed"],
            }
        )
    # Also compute exact required h_sink to achieve tj_max_c if possible.
    r_1d = sum(lay.resistance_k_w() for lay in layers)
    r_budget = (float(tj_max_c) - float(ambient_c)) / power_w - r_1d
    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "r_1d_stack_k_w": float(r_1d),
        "remaining_sink_budget_k_w": float(r_budget),
        "feasible_with_air": bool(r_budget > 0.0 and any(r["passed"] for r in rows)),
        "min_velocity_m_s": next((r["velocity_m_s"] for r in rows if r["passed"]), None),
        "sweep": rows,
    }


__all__ = [
    "ThermalLayer",
    "evaluate_thermal_interface_stack",
    "lee_spreading_resistance_k_w",
    "sweep_airflow_velocity",
]
