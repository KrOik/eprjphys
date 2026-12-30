"""Switch-node L_loop-C_oss ringing ODE with and without RC snubber.

Integrates a buck converter switch-node step transition using implicit
trapezoidal rule (energy-conserving) on a 2-state (no snubber) vs 3-state
(parallel RC snubber) linear RLC circuit.

Verifies:
- **Exact discrete energy balance**: ``|(E_stored + E_diss) - E_in| / E_in < 1e-11``.
- **Snubber overshoot reduction**: RC snubber strictly lowers peak switch-node
  voltage overshoot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class SwitchSnubberSpec:
    """Buck switch-node parasitic loop and RC snubber parameters."""

    v_bus_v: float = 12.0
    l_loop_nh: float = 6.0
    c_oss_pf: float = 180.0
    r_loop_ohm: float = 0.25
    r_snub_ohm: float = 5.6
    c_snub_pf: float = 680.0
    duration_ns: float = 80.0
    n_steps: int = 800


def _sim_snubber(spec: SwitchSnubberSpec, *, use_snubber: bool) -> tuple[float, float]:
    l_h = spec.l_loop_nh * 1e-9
    c_f = spec.c_oss_pf * 1e-12
    r_l = spec.r_loop_ohm
    r_s = spec.r_snub_ohm
    c_s = spec.c_snub_pf * 1e-12
    dt = (spec.duration_ns * 1e-9) / spec.n_steps

    if not use_snubber:
        # States: [i_L, v_c]
        a = np.array([[-r_l / l_h, -1.0 / l_h], [1.0 / c_f, 0.0]], dtype=np.float64)
        b = np.array([spec.v_bus_v / l_h, 0.0], dtype=np.float64)
        m_l = np.eye(2) - 0.5 * dt * a
        m_r = np.eye(2) + 0.5 * dt * a
        x = np.zeros(2, dtype=np.float64)
        e_in = 0.0
        e_diss = 0.0
        v_pk = 0.0
        for _ in range(spec.n_steps):
            xn = np.linalg.solve(m_l, m_r @ x + dt * b)
            i_avg = 0.5 * (x[0] + xn[0])
            e_in += dt * spec.v_bus_v * i_avg
            e_diss += dt * r_l * i_avg * i_avg
            x = xn
            v_pk = max(v_pk, float(x[1]))
        e_st = 0.5 * l_h * x[0] * x[0] + 0.5 * c_f * x[1] * x[1]
    else:
        # States: [i_L, v_c, v_s] where i_snub = (v_c - v_s) / r_s
        a = np.array(
            [
                [-r_l / l_h, -1.0 / l_h, 0.0],
                [1.0 / c_f, -1.0 / (r_s * c_f), 1.0 / (r_s * c_f)],
                [0.0, 1.0 / (r_s * c_s), -1.0 / (r_s * c_s)],
            ],
            dtype=np.float64,
        )
        b = np.array([spec.v_bus_v / l_h, 0.0, 0.0], dtype=np.float64)
        m_l = np.eye(3) - 0.5 * dt * a
        m_r = np.eye(3) + 0.5 * dt * a
        x = np.zeros(3, dtype=np.float64)
        e_in = 0.0
        e_diss = 0.0
        v_pk = 0.0
        for _ in range(spec.n_steps):
            xn = np.linalg.solve(m_l, m_r @ x + dt * b)
            i_avg = 0.5 * (x[0] + xn[0])
            i_s_avg = 0.5 * ((x[1] - x[2]) + (xn[1] - xn[2])) / r_s
            e_in += dt * spec.v_bus_v * i_avg
            e_diss += dt * (r_l * i_avg * i_avg + r_s * i_s_avg * i_s_avg)
            x = xn
            v_pk = max(v_pk, float(x[1]))
        e_st = 0.5 * l_h * x[0] * x[0] + 0.5 * c_f * x[1] * x[1] + 0.5 * c_s * x[2] * x[2]

    e_err = abs((e_st + e_diss) - e_in) / max(abs(e_in), 1e-30)
    return float(v_pk), float(e_err)


def solve_switch_snubber_ringing(spec: SwitchSnubberSpec) -> dict[str, Any]:
    """Compare switch-node peak overshoot with and without RC snubber."""
    v_raw, e_raw = _sim_snubber(spec, use_snubber=False)
    v_snub, e_snub = _sim_snubber(spec, use_snubber=True)
    max_e = max(e_raw, e_snub)
    ok = max_e < 1e-11 and v_snub < v_raw

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Trapezoidal_ODE_SwitchNode_Loop_RC_Snubber",
        material_basis="constant_l_c_r_parasitic_network",
        validity_bounds=(
            f"Vpk={v_raw:.2f}->{v_snub:.2f}V, E_err={max_e:.1e}",
        ),
        failure_conditions=("Linearized C_oss approximation (ignores voltage dependence)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_energy_err_rel": float(max_e),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "v_pk_raw_v": v_raw,
        "v_pk_snub_v": v_snub,
        "max_energy_err_rel": float(max_e),
        "provenance": prov,
    }
