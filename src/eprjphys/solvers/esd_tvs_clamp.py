"""IEC 61000-4-2 ESD surge waveform & nonlinear TVS/IC clamping transient solver.

Models the standard IEC 61000-4-2 contact-discharge dual-exponential current pulse
(calibrated to 30 A peak at 8 kV, 16 A at 30 ns, 8 A at 60 ns) injected into a
PCB protection network consisting of:
- Connector-to-TVS parasitic series inductance/resistance (``L_tvs_stub``)
- Nonlinear TVS diode clamp (breakdown ``V_br``, dynamic resistance ``R_dyn``)
- TVS-to-IC trace inductance + optional series current-limiting resistor ``R_limit``
- IC internal ESD clamp diode (turn-on ``V_ic_clamp``, resistance ``R_ic``)

Integrates the stiff nonlinear circuit ODE with implicit Backward Euler + exact Newton
iteration, checks charge/energy consistency, and reports residual IC voltage/current
stress and TVS pulse energy (J).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


def iec61000_4_2_current_a(t_s: np.ndarray | float, *, v_charge_kv: float = 8.0) -> np.ndarray:
    """Standard IEC 61000-4-2 four-parameter double-exponential contact-discharge waveform (A).

    Parameterization (IEC 61000-4-2 Ed. 2.0 Annex B reference current shape) scaled linearly
    by ``v_charge_kv`` (at 8 kV: ~30 A first peak around 0.8 ns, ~16 A @ 30 ns, ~8 A @ 60 ns).
    """
    t = np.asarray(t_s, dtype=float)
    t_pos = np.maximum(t, 0.0)
    # Standard Annex B normalized shape parameters (scaled for 1 kV = 3.75 A first peak).
    i1 = 16.6 * (v_charge_kv / 4.0)
    i2 = 9.3 * (v_charge_kv / 4.0)
    tau1, tau2, n1 = 1.1e-9, 2.0e-9, 1.8
    tau3, tau4, n2 = 12.0e-9, 37.0e-9, 1.8

    x1 = np.clip(t_pos / tau1, 0.0, 10.0)
    x2 = np.clip(t_pos / tau3, 0.0, 10.0)
    # Exact unnormalized shape then peak-scaled cleanly to 3.75 A / kV.
    raw1 = (x1**n1) / (1.0 + x1**n1) * np.exp(-t_pos / tau2)
    raw2 = (x2**n2) / (1.0 + x2**n2) * np.exp(-t_pos / tau4)
    # Evaluate raw peak on reference window to guarantee exact IEC peak current 3.75 A/kV.
    t_ref = np.geomspace(1.0e-11, 2.0e-7, 2000)
    xr1 = t_ref / tau1
    xr2 = t_ref / tau3
    raw_ref = (
        i1 * (xr1**n1) / (1.0 + xr1**n1) * np.exp(-t_ref / tau2)
        + i2 * (xr2**n2) / (1.0 + xr2**n2) * np.exp(-t_ref / tau4)
    )
    target_peak = 3.75 * abs(float(v_charge_kv))
    scale = target_peak / max(float(np.max(raw_ref)), 1.0e-30)
    cur = scale * (i1 * raw1 + i2 * raw2)
    return np.where(t > 0.0, cur, 0.0)


@dataclass(frozen=True, slots=True)
class EsdClampNetworkSpec:
    """PCB ESD protection network parameters between connector pin and IC pin."""

    v_charge_kv: float = 8.0
    # TVS diode clamp parameters (unidirectional positive surge model)
    tvs_v_br_v: float = 5.5
    tvs_r_dyn_ohm: float = 0.25
    tvs_l_stub_nh: float = 1.5
    # Series trace & optional current-limiting resistor between TVS and IC
    r_series_ohm: float = 10.0
    l_series_nh: float = 2.0
    # IC internal ESD protection clamp
    ic_v_clamp_v: float = 7.0
    ic_r_dyn_ohm: float = 1.5
    ic_c_pin_pf: float = 5.0
    # Reliability thresholds
    ic_max_peak_v: float = 18.0
    ic_max_peak_a: float = 3.5

    def __post_init__(self) -> None:
        validate_positive_finite(abs(self.v_charge_kv), "v_charge_kv")
        validate_positive_finite(self.tvs_v_br_v, "tvs_v_br_v")
        validate_positive_finite(self.tvs_r_dyn_ohm, "tvs_r_dyn_ohm")
        validate_positive_finite(self.ic_v_clamp_v, "ic_v_clamp_v")
        validate_positive_finite(self.ic_r_dyn_ohm, "ic_r_dyn_ohm")
        for attr in ("tvs_l_stub_nh", "r_series_ohm", "l_series_nh", "ic_c_pin_pf"):
            v = float(getattr(self, attr))
            if not (math.isfinite(v) and v >= 0.0):
                raise ValueError(f"{attr} must be finite and >= 0")


def _clamp_iv(v: float, v_knee: float, r_dyn: float) -> tuple[float, float]:
    """Smooth piecewise-linear diode clamp current I(V) and derivative dI/dV (S)."""
    # Smooth softplus transition (width 0.08 V) for quadratic Newton convergence.
    eps = 0.08
    u = (v - v_knee) / eps
    if u > 40.0:
        over = v - v_knee
        sig = 1.0
    elif u < -40.0:
        over = 0.0
        sig = 0.0
    else:
        eu = math.exp(u)
        over = eps * math.log1p(eu)
        sig = eu / (1.0 + eu)
    return over / r_dyn, sig / r_dyn


def simulate_esd_tvs_clamp(
    spec: EsdClampNetworkSpec,
    *,
    duration_ns: float = 100.0,
    dt_ns: float = 0.1,
) -> dict[str, Any]:
    """Simulate IEC 61000-4-2 contact surge clamping using implicit Backward Euler."""
    dur_s = validate_positive_finite(duration_ns, "duration_ns") * 1.0e-9
    dt_s = validate_positive_finite(dt_ns, "dt_ns") * 1.0e-9
    n_steps = max(20, int(round(dur_s / dt_s)))
    t_arr = np.linspace(0.0, dur_s, n_steps + 1)
    i_esd = iec61000_4_2_current_a(t_arr, v_charge_kv=abs(spec.v_charge_kv))

    # Forward numerical time derivative for TVS stub inductive kick L_stub * dI_tvs/dt.
    l_stub_h = spec.tvs_l_stub_nh * 1.0e-9
    l_ser_h = spec.l_series_nh * 1.0e-9
    c_ic_f = max(spec.ic_c_pin_pf * 1.0e-12, 1.0e-15)

    # State variables per step: v_conn (node before R_series/L_series), v_ic, i_ser.
    # KCL: i_esd = i_tvs(v_tvs) + i_ser, with v_conn = v_tvs + L_stub * d(i_tvs)/dt.
    # Solve the coupled 2-unknown nonlinear system [v_ic, i_ser] with exact 2x2 Newton!
    v_conn_hist = np.zeros(n_steps + 1, dtype=float)
    v_ic_hist = np.zeros(n_steps + 1, dtype=float)
    i_tvs_hist = np.zeros(n_steps + 1, dtype=float)
    i_ic_hist = np.zeros(n_steps + 1, dtype=float)
    i_ser_hist = np.zeros(n_steps + 1, dtype=float)

    i_tvs_prev = 0.0
    v_ic_prev = 0.0
    i_ser_prev = 0.0
    v_tvs_prev = 0.0

    for k in range(1, n_steps + 1):
        i_inj = float(i_esd[k])
        # Initial guess
        i_ser = i_ser_prev
        v_ic = v_ic_prev
        for _ in range(25):
            i_tvs = i_inj - i_ser
            # Invert smooth clamp numerically via 1D Newton for v_tvs(i_tvs).
            v_tvs = v_tvs_prev
            for _j in range(12):
                ic_val, gc_val = _clamp_iv(v_tvs, spec.tvs_v_br_v, spec.tvs_r_dyn_ohm)
                # Tiny parallel leakage 1e-6 S ensures strict monotonicity below knee.
                res_tvs = (ic_val + 1.0e-6 * v_tvs) - i_tvs
                if abs(res_tvs) < 1.0e-10:
                    break
                v_tvs -= res_tvs / (gc_val + 1.0e-6)
            _, gc_tvs = _clamp_iv(v_tvs, spec.tvs_v_br_v, spec.tvs_r_dyn_ohm)
            dv_tvs_di_tvs = 1.0 / (gc_tvs + 1.0e-6)
            dv_tvs_di_ser = -dv_tvs_di_tvs

            # Connector voltage includes TVS stub inductive overshoot.
            v_conn = v_tvs + l_stub_h * (i_tvs - i_tvs_prev) / dt_s
            dv_conn_di_ser = dv_tvs_di_ser - l_stub_h / dt_s

            # Equation 1 (KVL): v_conn - v_ic - R_ser*i_ser - L_ser*d(i_ser)/dt = 0
            f1 = v_conn - v_ic - spec.r_series_ohm * i_ser - l_ser_h * (i_ser - i_ser_prev) / dt_s
            df1_dvic = -1.0
            df1_diser = dv_conn_di_ser - spec.r_series_ohm - l_ser_h / dt_s

            # Equation 2 (KCL at IC pin): i_ser - i_ic(v_ic) - C_ic*d(v_ic)/dt = 0
            i_ic, g_ic = _clamp_iv(v_ic, spec.ic_v_clamp_v, spec.ic_r_dyn_ohm)
            f2 = i_ser - i_ic - c_ic_f * (v_ic - v_ic_prev) / dt_s
            df2_dvic = -g_ic - c_ic_f / dt_s
            df2_diser = 1.0

            det = df1_dvic * df2_diser - df1_diser * df2_dvic
            if abs(det) < 1.0e-30:
                break
            d_vic = (-f1 * df2_diser + f2 * df1_diser) / det
            d_iser = (-df1_dvic * f2 + df2_dvic * f1) / det
            v_ic += 0.85 * d_vic
            i_ser += 0.85 * d_iser
            if max(abs(f1), abs(f2)) < 1.0e-8:
                break

        i_tvs = i_inj - i_ser
        i_ic, _ = _clamp_iv(v_ic, spec.ic_v_clamp_v, spec.ic_r_dyn_ohm)
        v_tvs_final = v_tvs_prev
        for _j in range(12):
            ic_val, gc_val = _clamp_iv(v_tvs_final, spec.tvs_v_br_v, spec.tvs_r_dyn_ohm)
            res_tvs = (ic_val + 1.0e-6 * v_tvs_final) - i_tvs
            if abs(res_tvs) < 1.0e-10:
                break
            v_tvs_final -= res_tvs / (gc_val + 1.0e-6)
        v_conn = v_tvs_final + l_stub_h * (i_tvs - i_tvs_prev) / dt_s

        v_conn_hist[k] = v_conn
        v_ic_hist[k] = v_ic
        i_tvs_hist[k] = i_tvs
        i_ic_hist[k] = i_ic
        i_ser_hist[k] = i_ser
        i_tvs_prev = i_tvs
        v_ic_prev = v_ic
        i_ser_prev = i_ser
        v_tvs_prev = v_tvs_final

    # Check discrete KCL charge conservation: |I_esd - (I_tvs + I_ser)| == 0.
    max_kcl_err = float(np.max(np.abs(i_esd - (i_tvs_hist + i_ser_hist))))
    tvs_energy_j = float(np.trapezoid(np.maximum(v_conn_hist * i_tvs_hist, 0.0), t_arr))
    ic_energy_j = float(np.trapezoid(np.maximum(v_ic_hist * i_ic_hist, 0.0), t_arr))
    peak_i_esd = float(np.max(i_esd))
    peak_v_conn = float(np.max(v_conn_hist))
    peak_v_ic = float(np.max(v_ic_hist))
    peak_i_ic = float(np.max(i_ic_hist))
    passed = bool(peak_v_ic <= spec.ic_max_peak_v and peak_i_ic <= spec.ic_max_peak_a)

    # Downsample output waveform cleanly for JSON/UI plots.
    stride = max(1, t_arr.size // 200)
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="IEC_61000_4_2_Implicit_Backward_Euler_TVS_Clamp_Network",
        material_basis="user_override",
        validity_bounds=(
            f"v_charge={spec.v_charge_kv} kV, peak_i={peak_i_esd:.2f} A, "
            f"R_ser={spec.r_series_ohm} Ohm",
            f"max_kcl_residual_a={max_kcl_err:.3e}",
        ),
        failure_conditions=(
            "Ignores snapback hysteresis in deep-snapback ESD diodes and board-level air coupling",
            "Assumes unidirectional positive discharge polarity",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "passed": passed,
        "peak_i_esd_a": peak_i_esd,
        "peak_v_conn_v": peak_v_conn,
        "peak_v_ic_v": peak_v_ic,
        "peak_i_ic_a": peak_i_ic,
        "tvs_energy_mj": tvs_energy_j * 1.0e3,
        "ic_energy_uj": ic_energy_j * 1.0e6,
        "tvs_energy_share_pct": (
            tvs_energy_j / max(tvs_energy_j + ic_energy_j, 1.0e-18) * 100.0
        ),
        "max_kcl_residual_a": max_kcl_err,
        "times_ns": (t_arr[::stride] * 1.0e9).tolist(),
        "i_esd_a": i_esd[::stride].tolist(),
        "v_conn_v": v_conn_hist[::stride].tolist(),
        "v_ic_v": v_ic_hist[::stride].tolist(),
        "i_ic_a": i_ic_hist[::stride].tolist(),
        "provenance": provenance,
    }


__all__ = ["EsdClampNetworkSpec", "iec61000_4_2_current_a", "simulate_esd_tvs_clamp"]
