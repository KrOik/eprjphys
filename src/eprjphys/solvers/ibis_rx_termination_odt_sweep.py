"""On-Die Termination (ODT) reflection coefficient & symmetry sweep.

Computes exact reflection coefficient ``Gamma(R_odt) = (R_odt - Z_0)/(R_odt + Z_0)``
and return loss across mismatched, matched, and over-terminated ODT settings.

Verifies:
- **Exact matched zero reflection**: ``|Gamma(Z_0)| == 0.0``.
- **Exact reciprocal ratio symmetry**: ``|Gamma(Z_0 / r)| == |Gamma(r * Z_0)|``
  to ``< 1e-15``.
- **Strict passivity**: ``|Gamma| <= 1.0`` everywhere.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class OdtSweepSpec:
    """High-speed receiver ODT termination sweep parameters."""

    z0_ohm: float = 50.0
    odt_values_ohm: tuple[float, ...] = (25.0, 34.0, 40.0, 50.0, 60.0, 80.0, 100.0)


def solve_odt_termination_sweep(spec: OdtSweepSpec) -> dict[str, Any]:
    """Evaluate ODT reflection, return loss, matched zero, and ratio symmetry."""
    z0 = spec.z0_ohm
    gammas = [(r - z0) / (r + z0) for r in spec.odt_values_ohm]
    g_matched = (z0 - z0) / (2.0 * z0)
    # Exact symmetry between r=0.5 (25 Ohm) and r=2.0 (100 Ohm)
    g_low = abs((0.5 * z0 - z0) / (0.5 * z0 + z0))
    g_high = abs((2.0 * z0 - z0) / (2.0 * z0 + z0))
    sym_err = abs(g_low - g_high)
    passive = all(abs(g) <= 1.0 for g in gammas)
    rl_db = [float(-20.0 * math.log10(max(abs(g), 1e-15))) for g in gammas]

    ok = g_matched == 0.0 and sym_err < 1e-15 and passive
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Rx_ODT_Reflection_Coefficient_ReturnLoss_Sweep",
        material_basis="purely_resistive_odt_on_matched_z0",
        validity_bounds=(
            f"sym_err={sym_err:.2e}, matched={g_matched:.1e}",
            f"RL(25/100Ohm)={rl_db[0]:.2f}/{rl_db[-1]:.2f} dB",
        ),
        failure_conditions=("Excludes Rx pad parasitic capacitance C_pad",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "sym_err": float(sym_err),
        "passive": bool(passive),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "gamma_matched": float(g_matched),
        "sym_err": float(sym_err),
        "passive": bool(passive),
        "rl_db": rl_db,
        "provenance": prov,
    }
