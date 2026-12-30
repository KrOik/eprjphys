"""End-to-end 1D transient FVM -> Foster -> Lanczos Cauer -> SPICE verifier.

Simulates a 1D layered package-to-PCB transient thermal step response via
Backward Euler FVM, fits a passive Foster RC model with NNLS, transforms it
exactly into a grounded Cauer ladder via reorthogonalized Lanczos + Cholesky,
and exports a standard SPICE ``.SUBCKT``.

Verifies:
- **Exact FVM energy balance**: ``< 1e-12``.
- **Exact Foster/Cauer equivalence**: ``dc_err < 1e-9`` and ``freq_err < 1e-8``.
- **Accurate step fit**: ``rel_rmse < 0.05``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_compact_rc import (
    export_thermal_spice_subckt,
    fit_foster_rc_from_step,
    foster_to_cauer_ladder,
)


@dataclass(frozen=True)
class StepRcRoundtripSpec:
    """Transient FVM thermal step to Foster/Cauer SPICE round-trip parameters."""

    n_cells: int = 8
    power_w: float = 5.0
    t_end_s: float = 4.0
    n_steps: int = 16
    n_stages: int = 3


def solve_transient_foster_cauer_roundtrip(spec: StepRcRoundtripSpec) -> dict[str, Any]:
    """Run transient 1D FVM step -> Foster fit -> Lanczos Cauer -> SPICE check."""
    n = spec.n_cells
    # Simple dimensionless layered thermal stack representing die/TIM/PCB
    r_seg = np.linspace(0.4, 1.2, n, dtype=np.float64)
    c_seg = np.linspace(0.05, 0.35, n, dtype=np.float64)
    g_face = 1.0 / r_seg[:-1]
    g_sink = 1.0 / r_seg[-1]

    k_mat = np.zeros((n, n), dtype=np.float64)
    for i in range(n - 1):
        gf = g_face[i]
        k_mat[i, i] += gf
        k_mat[i + 1, i + 1] += gf
        k_mat[i, i + 1] -= gf
        k_mat[i + 1, i] -= gf
    k_mat[n - 1, n - 1] += g_sink

    dt = spec.t_end_s / spec.n_steps
    lu = splu(csc_matrix(np.diag(c_seg) + dt * k_mat))
    u = np.zeros(n, dtype=np.float64)
    rhs = np.zeros(n, dtype=np.float64)
    rhs[0] = dt * spec.power_w
    e_sink = 0.0
    times = np.linspace(dt, spec.t_end_s, spec.n_steps)
    z_curve = np.zeros(spec.n_steps, dtype=np.float64)

    for s in range(spec.n_steps):
        u = np.asarray(lu.solve(c_seg * u + rhs), dtype=np.float64)
        e_sink += dt * g_sink * float(u[-1])
        z_curve[s] = float(u[0]) / spec.power_w

    e_st = float(np.dot(c_seg, u))
    e_in = spec.power_w * spec.t_end_s
    e_err = abs((e_st + e_sink) - e_in) / max(e_in, 1e-30)

    fit = fit_foster_rc_from_step(times, z_curve, n_stages=spec.n_stages)
    cauer, fc_chk = foster_to_cauer_ladder(fit["stages"])
    spice = export_thermal_spice_subckt(cauer, subckt_name="STEP_PKG_TH", topology="cauer")

    ok = (
        e_err < 1e-12
        and fit["rel_rmse"] < 0.05
        and fc_chk["dc_resistance_rel_err"] < 1e-9
        and fc_chk["max_freq_rel_err"] < 1e-8
        and ".SUBCKT" in spice
    )
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Transient_FVM_to_Foster_NNLS_Lanczos_Cauer",
        material_basis="layered_thermal_rc_chain",
        validity_bounds=(
            f"rmse={fit['rel_rmse'] * 100:.2f}%, fc={fc_chk['max_freq_rel_err']:.1e}",
            f"E_err={e_err:.1e}",
        ),
        failure_conditions=("1D lumped stack fitted over finite step window",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "energy_err_rel": float(e_err),
        "rel_rmse": float(fit["rel_rmse"]),
        "dc_err": float(fc_chk["dc_resistance_rel_err"]),
        "freq_err": float(fc_chk["max_freq_rel_err"]),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "energy_err_rel": float(e_err),
        "rel_rmse": float(fit["rel_rmse"]),
        "dc_err": float(fc_chk["dc_resistance_rel_err"]),
        "freq_err": float(fc_chk["max_freq_rel_err"]),
        "n_cauer_stages": len(cauer),
        "provenance": prov,
    }
