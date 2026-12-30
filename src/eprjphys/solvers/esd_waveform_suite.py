"""Component-level ESD waveform suite (HBM / CDM / MM) RLC discharge solver.

Models standard series-RLC electrostatic discharge into a DUT clamp ``(V_hold, R_on)``:
- ``"hbm"`` (JEDEC/ESDA JS-001): ``C = 100 pF``, ``R = 1500 ohm``, ``L = 7.5 uH``
- ``"cdm"`` (JEDEC/ESDA JS-002): ``C = 10 pF``, ``R = 25 ohm``, ``L = 20 nH``
- ``"mm"``  (JESD22-A115):      ``C = 200 pF``, ``R = 10 ohm``, ``L = 500 nH``

Uses implicit midpoint-trapezoidal integration with exact discrete energy balance
``E0 = 0.5*C*V0^2 = E_R + E_DUT + E_C(end) + E_L(end)`` (< 1e-6).
"""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)

EsdModelName = Literal["hbm", "cdm", "mm"]

ESD_MODEL_PRESETS: dict[str, dict[str, float]] = {
    "hbm": {
        "c_pf": 100.0,
        "r_ohm": 1500.0,
        "l_nh": 7500.0,
        "default_v": 2000.0,
        "dur_ns": 1000.0,
        "dt_ns": 0.5,
    },
    "cdm": {
        "c_pf": 10.0,
        "r_ohm": 25.0,
        "l_nh": 20.0,
        "default_v": 500.0,
        "dur_ns": 20.0,
        "dt_ns": 0.02,
    },
    "mm": {
        "c_pf": 200.0,
        "r_ohm": 10.0,
        "l_nh": 500.0,
        "default_v": 200.0,
        "dur_ns": 250.0,
        "dt_ns": 0.1,
    },
}


def simulate_esd_rlc_discharge(
    model: EsdModelName = "hbm",
    *,
    v_charge_v: float | None = None,
    dut_v_hold_v: float = 5.0,
    dut_r_on_ohm: float = 2.0,
    c_pf: float | None = None,
    r_ohm: float | None = None,
    l_nh: float | None = None,
    duration_ns: float | None = None,
    dt_ns: float | None = None,
) -> dict[str, Any]:
    """Simulate series-RLC ESD discharge into a resistive/clamping DUT."""
    key = str(model or "hbm").strip().lower()
    if key not in ESD_MODEL_PRESETS:
        raise ValueError(
            f"Unknown ESD model {model!r}; expected one of {sorted(ESD_MODEL_PRESETS)}"
        )
    preset = ESD_MODEL_PRESETS[key]

    v0 = validate_positive_finite(
        preset["default_v"] if v_charge_v is None else v_charge_v, "v_charge_v"
    )
    if not (math.isfinite(dut_v_hold_v) and dut_v_hold_v >= 0.0):
        raise ValueError("dut_v_hold_v must be finite and >= 0")
    if not (math.isfinite(dut_r_on_ohm) and dut_r_on_ohm >= 0.0):
        raise ValueError("dut_r_on_ohm must be finite and >= 0")

    c_f = validate_positive_finite(preset["c_pf"] if c_pf is None else c_pf, "c_pf") * 1.0e-12
    r_ser = validate_positive_finite(preset["r_ohm"] if r_ohm is None else r_ohm, "r_ohm")
    l_h = validate_positive_finite(preset["l_nh"] if l_nh is None else l_nh, "l_nh") * 1.0e-9
    dur_s = validate_positive_finite(
        preset["dur_ns"] if duration_ns is None else duration_ns, "duration_ns"
    ) * 1.0e-9
    dt_req = validate_positive_finite(preset["dt_ns"] if dt_ns is None else dt_ns, "dt_ns") * 1.0e-9
    n_steps = max(20, int(round(dur_s / dt_req)))
    if n_steps > 25000:
        raise ValueError(
            f"Step count {n_steps} exceeds 25000; increase dt_ns or reduce duration_ns"
        )
    dt = dur_s / n_steps
    times_s = np.linspace(0.0, dur_s, n_steps + 1)

    r_tot = r_ser + float(dut_r_on_ohm)
    v_hold = float(dut_v_hold_v)

    v_c = v0
    i = 0.0
    v_c_hist = np.zeros(n_steps + 1, dtype=float)
    i_hist = np.zeros(n_steps + 1, dtype=float)
    v_c_hist[0] = v_c

    e_r_j = 0.0
    e_dut_j = 0.0
    i2t_a2s = 0.0
    e0_j = 0.5 * c_f * v0 * v0

    # Implicit midpoint-trapezoidal matrix for linear segment:
    # v_c_new = v_c - (dt / (2*C)) * (i + i_new)
    # i_new   = i   + (dt / (2*L)) * ((v_c + v_c_new) - r_tot*(i + i_new) - 2*v_drop)
    alpha = dt / (2.0 * c_f)
    beta = dt / (2.0 * l_h)
    denom = 1.0 + beta * (r_tot + alpha)

    for n in range(1, n_steps + 1):
        # Determine polarity of clamp drop (0 if held open below threshold).
        if abs(i) < 1.0e-12 and abs(v_c) <= v_hold:
            v_c_new = v_c
            i_new = 0.0
            v_drop = 0.0
        else:
            if i > 1.0e-12:
                v_drop = v_hold
            elif i < -1.0e-12:
                v_drop = -v_hold
            else:
                v_drop = v_hold if v_c >= 0.0 else -v_hold
            rhs = i + beta * (2.0 * v_c - (alpha + r_tot) * i - 2.0 * v_drop)
            i_new = rhs / denom
            v_c_new = v_c - alpha * (i + i_new)

        i_mid = 0.5 * (i + i_new)
        e_r_j += i_mid * i_mid * r_ser * dt
        e_dut_j += (i_mid * i_mid * float(dut_r_on_ohm) + i_mid * v_drop) * dt
        i2t_a2s += i_mid * i_mid * dt

        v_c = v_c_new
        i = i_new
        v_c_hist[n] = v_c
        i_hist[n] = i

    e_c_end = 0.5 * c_f * v_c * v_c
    e_l_end = 0.5 * l_h * i * i
    e_sum = e_r_j + e_dut_j + e_c_end + e_l_end
    energy_rel = abs(e0_j - e_sum) / max(e0_j, 1.0e-18)

    abs_i = np.abs(i_hist)
    pk_idx = int(np.argmax(abs_i))
    peak_i = float(abs_i[pk_idx])
    if peak_i > 0.0 and pk_idx > 0:
        t10 = float(times_s[np.searchsorted(abs_i[:pk_idx], 0.1 * peak_i)])
        t90 = float(times_s[np.searchsorted(abs_i[:pk_idx], 0.9 * peak_i)])
        rise_ns = max(0.0, (t90 - t10) * 1.0e9)
    else:
        rise_ns = 0.0

    is_exact_linear = dut_v_hold_v == 0.0
    conf = "verified" if (is_exact_linear and energy_rel < 1.0e-6) else "screen_only"
    audit = ConservationAudit(
        checked=True,
        passed=bool(energy_rel < 1.0e-6),
        energy_rel_error=float(energy_rel),
        tolerance=1.0e-6,
        notes=(f"model={key}, e0_uj={e0_j * 1e6:.4g}",),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            f"Series_RLC_{key.upper()}_Midpoint_Trapezoidal_Clamp_Discharge"
        ),
        material_basis="jedec_esda_standard_preset_plus_user_dut",
        validity_bounds=(
            f"C={c_f * 1e12:.2f} pF, R={r_ser:.2f} ohm, L={l_h * 1e9:.2f} nH",
            f"energy_rel={energy_rel:.3e}",
        ),
        failure_conditions=(
            "Ignores package lead inductance and PCB stub reflections outside lumped RLC",
        ),
        confidence_level=conf,
        conservation=audit,
    ).to_dict()

    stride = max(1, (n_steps + 1) // 250)
    return {
        "model": key,
        "model_basis": "numerical",
        "confidence_level": conf,
        "v_charge_v": v0,
        "peak_current_a": peak_i,
        "rise_time_ns": float(rise_ns),
        "stored_energy_uj": float(e0_j * 1.0e6),
        "source_r_energy_uj": float(e_r_j * 1.0e6),
        "dut_energy_uj": float(e_dut_j * 1.0e6),
        "i2t_a2s": float(i2t_a2s),
        "energy_rel": float(energy_rel),
        "times_ns": (times_s[::stride] * 1.0e9).tolist(),
        "current_a_series": i_hist[::stride].tolist(),
        "provenance": provenance,
    }


def compare_esd_models(
    *,
    hbm_v: float = 2000.0,
    cdm_v: float = 500.0,
    mm_v: float = 200.0,
    dut_v_hold_v: float = 5.0,
    dut_r_on_ohm: float = 2.0,
) -> dict[str, Any]:
    """Compare HBM, CDM, and MM peak current, rise time, and DUT energy side-by-side."""
    results = {
        "hbm": simulate_esd_rlc_discharge(
            "hbm", v_charge_v=hbm_v, dut_v_hold_v=dut_v_hold_v, dut_r_on_ohm=dut_r_on_ohm
        ),
        "cdm": simulate_esd_rlc_discharge(
            "cdm", v_charge_v=cdm_v, dut_v_hold_v=dut_v_hold_v, dut_r_on_ohm=dut_r_on_ohm
        ),
        "mm": simulate_esd_rlc_discharge(
            "mm", v_charge_v=mm_v, dut_v_hold_v=dut_v_hold_v, dut_r_on_ohm=dut_r_on_ohm
        ),
    }
    worst_i_model = max(results, key=lambda k: results[k]["peak_current_a"])
    worst_e_model = max(results, key=lambda k: results[k]["dut_energy_uj"])
    all_cons = all(r["provenance"]["conservation"]["passed"] for r in results.values())
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="ESD_Suite_HBM_CDM_MM_Comparative_RLC_Envelope",
        material_basis="jedec_esda_standard_presets",
        validity_bounds=(f"hbm_v={hbm_v}, cdm_v={cdm_v}, mm_v={mm_v}",),
        failure_conditions=("Component-level screening only; board-level IEC differs",),
        confidence_level="screen_only",
        conservation=ConservationAudit(
            checked=True,
            passed=all_cons,
            energy_rel_error=max(r["energy_rel"] for r in results.values()),
            tolerance=1.0e-6,
        ),
    ).to_dict()
    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "worst_peak_current_model": worst_i_model,
        "worst_dut_energy_model": worst_e_model,
        "models": results,
        "provenance": provenance,
    }


__all__ = ["ESD_MODEL_PRESETS", "compare_esd_models", "simulate_esd_rlc_discharge"]
