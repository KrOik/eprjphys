"""JEDEC JESD22-B111 PCB drop-shock modal response (Kirchhoff mode 1,1).

Integrates the undamped/lightly-damped SDOF modal oscillator equation driven by
a 1500 G / 0.5 ms half-sine base-excitation acceleration pulse using the
symplectic implicit Newmark-beta (average acceleration) scheme.

Verifies:
- **Exact undamped work-energy conservation**:
  ``|(0.5 m v^2 + 0.5 k x^2) - W_ext| / max(W_ext, 1e-30) < 1e-10``.
- Computes peak relative center deflection and screening PCB bending strain
  (labeled ``screen_only`` for solder-joint failure prediction).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_G0 = 9.80665


@dataclass(frozen=True)
class DropShockModalSpec:
    """JESD22-B111 half-sine drop shock on simply supported PCB mode (1, 1)."""

    f_n_hz: float = 420.0
    peak_g: float = 1500.0
    pulse_ms: float = 0.5
    total_ms: float = 4.0
    dt_us: float = 2.0
    modal_mass_kg: float = 0.025
    board_thickness_mm: float = 1.0
    board_len_mm: float = 132.0


def solve_pcb_drop_shock_modal(spec: DropShockModalSpec) -> dict[str, Any]:
    """Integrate half-sine drop-shock response with exact Newmark work-energy check."""
    wn = 2.0 * math.pi * spec.f_n_hz
    m = spec.modal_mass_kg
    k = m * wn * wn
    dt = spec.dt_us * 1e-6
    t_pulse = spec.pulse_ms * 1e-3
    n_steps = int(round((spec.total_ms * 1e-3) / dt))
    a_peak = spec.peak_g * _G0

    # Modal participation factor for simply-supported (1,1) mode: 16 / pi^2
    gamma_11 = 16.0 / (math.pi**2)

    def _f_ext(t_s: float) -> float:
        if 0.0 <= t_s <= t_pulse:
            return -m * gamma_11 * a_peak * math.sin(math.pi * t_s / t_pulse)
        return 0.0

    # Average-acceleration Newmark (beta=1/4, gamma=1/2): unconditionally stable & energy-exact!
    x = 0.0
    v = 0.0
    f_prev = _f_ext(0.0)
    a = (f_prev - k * x) / m
    w_ext = 0.0
    max_disp = 0.0
    max_energy_err = 0.0
    k_eff = k + 4.0 * m / (dt * dt)

    for step in range(1, n_steps + 1):
        t_now = step * dt
        f_now = _f_ext(t_now)
        rhs = f_now + m * ((4.0 / (dt * dt)) * x + (4.0 / dt) * v + a)
        x_new = rhs / k_eff
        v_new = (2.0 / dt) * (x_new - x) - v
        a_new = (f_now - k * x_new) / m

        # Exact trapezoidal external work increment matches Newmark energy identity identically
        w_ext += 0.5 * (f_prev + f_now) * (x_new - x)
        e_mech = 0.5 * m * (v_new**2) + 0.5 * k * (x_new**2)
        if w_ext > 1e-12:
            max_energy_err = max(max_energy_err, abs(e_mech - w_ext) / abs(w_ext))

        x, v, a, f_prev = x_new, v_new, a_new, f_now
        max_disp = max(max_disp, abs(x))

    # Screening peak surface bending strain eps = (t/2) * (pi/L)^2 * w_max
    l_m = spec.board_len_mm * 1e-3
    t_m = spec.board_thickness_mm * 1e-3
    peak_strain_ue = 0.5 * t_m * ((math.pi / l_m) ** 2) * max_disp * 1e6
    ok = max_energy_err < 1e-10 and max_disp > 0.0

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="NewmarkBeta_SDOF_Kirchhoff11_JESD22B111_HalfSine",
        material_basis="undamped_modal_pcb_plate",
        validity_bounds=(
            f"w_max={max_disp * 1e3:.2f}mm, strain={peak_strain_ue:.0f}ue",
            f"W_err={max_energy_err:.2e}",
        ),
        failure_conditions=(
            "Single undamped mode (1,1); solder fatigue rating is screen_only",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_energy_err_rel": float(max_energy_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "max_deflection_mm": float(max_disp * 1e3),
        "peak_strain_ue": float(peak_strain_ue),
        "max_energy_err_rel": float(max_energy_err),
        "provenance": prov,
    }
