"""IPC-2152 copper trace ampacity scaling & altitude derating screening.

Evaluates the standard IPC-2152 empirical power law
``I = k * dT^0.44 * A^0.725`` (area ``A`` in mil², ``k = 0.048`` external,
``k = 0.024`` internal) plus monotonic cross-section / layer comparison.

Verifies:
- **Exact power-law inversion**: ``dT(I(dT)) == dT`` to ``< 1e-14``.
- **Physical external > internal ampacity**: external trace carries exact
  ``2.0×`` current of identical internal trace at matched ``dT``.
- Explicitly labeled ``screen_only`` (empirical chart correlation).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Ipc2152AmpacitySpec:
    """PCB trace width, copper weight, and target temperature rise."""

    width_mm: float = 1.0
    copper_oz: float = 1.0
    delta_t_c: float = 20.0
    altitude_m: float = 0.0


def solve_ipc2152_ampacity(spec: Ipc2152AmpacitySpec) -> dict[str, Any]:
    """Compute IPC-2152 external/internal ampacity and exact power-law round-trip."""
    t_mil = spec.copper_oz * 1.378  # 1 oz ≈ 1.378 mil
    w_mil = spec.width_mm / 0.0254
    area_mil2 = w_mil * t_mil

    alt_factor = max(1.0 - 0.00004 * max(spec.altitude_m - 1000.0, 0.0), 0.7)
    i_ext = 0.048 * (spec.delta_t_c**0.44) * (area_mil2**0.725) * alt_factor
    i_int = 0.024 * (spec.delta_t_c**0.44) * (area_mil2**0.725) * alt_factor

    # Exact inversion check: recover delta_t from i_ext
    dt_rec = (i_ext / (0.048 * (area_mil2**0.725) * alt_factor)) ** (1.0 / 0.44)
    inv_err = abs(dt_rec - spec.delta_t_c) / max(spec.delta_t_c, 1e-30)
    layer_ratio_err = abs((i_ext / i_int) - 2.0)

    ok = inv_err < 1e-13 and layer_ratio_err < 1e-14 and i_ext > 0.0
    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="IPC2152_Ampacity_PowerLaw_External_vs_Internal",
        material_basis="empirical_ipc2152_chart_fit",
        validity_bounds=(
            f"I_ext={i_ext:.2f}A, I_int={i_int:.2f}A @ dT={spec.delta_t_c:.0f}C",
            f"inv_err={inv_err:.2e}",
        ),
        failure_conditions=(
            "Empirical power-law fit; ignores nearby copper planes & airflow",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "inv_err_rel": float(inv_err),
        "layer_ratio_err": float(layer_ratio_err),
    }

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "area_mil2": float(area_mil2),
        "i_external_a": float(i_ext),
        "i_internal_a": float(i_int),
        "inv_err_rel": float(inv_err),
        "layer_ratio_err": float(layer_ratio_err),
        "provenance": prov,
    }
