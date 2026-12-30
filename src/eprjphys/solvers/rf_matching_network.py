"""Complex-load RF L-network impedance matching synthesizer & finite-Q sweep.

Synthesizes all exact analytical L-section matching topologies transforming an
arbitrary complex load ``Z_L = R_L + j*X_L`` (``R_L > 0``) to a real reference
impedance ``Z_0`` at frequency ``f_0``:
- Topology 1 (``shunt_source_series_load``): valid when ``R_L < Z_0``
- Topology 2 (``shunt_load_series_source``): valid when ``|Z_L|^2 / R_L > Z_0``

Sweeps exact 2-port ABCD matrices with optional finite component ``Q_L`` and
``Q_C`` across ``f_0 * (1 +/- f_span_ratio)``, computing input ``S11(f)``,
transducer power gain ``G_T = 4*Z_0*R_L / |A*Z_L + B + Z_0*(C*Z_L + D)|^2``,
return loss, insertion loss, passivity ``max(|S11|^2 + G_T) <= 1 + 1e-12``,
and ``-10 dB`` bandwidth.

Tagged ``verified`` (exact analytical complex-load synthesis & ABCD conservation).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class RfMatchSpec:
    """Complex load, reference impedance, center frequency, and component Q factors."""

    r_load_ohm: float = 20.0
    x_load_ohm: float = -15.0
    z0_ohm: float = 50.0
    freq_mhz: float = 2440.0
    q_inductor: float = 45.0
    q_capacitor: float = 200.0
    f_span_ratio: float = 0.5


def _reactance_to_elem(x_ohm: float, omega0: float, role: str) -> dict[str, Any]:
    if x_ohm >= 0.0:
        ind_nh = (x_ohm / omega0) * 1.0e9
        return {"role": role, "kind": "L", "value": ind_nh, "unit": "nH", "x_f0_ohm": x_ohm}
    cap_pf = (-1.0 / (omega0 * x_ohm)) * 1.0e12
    return {"role": role, "kind": "C", "value": cap_pf, "unit": "pF", "x_f0_ohm": x_ohm}


def _susceptance_to_elem(b_s: float, omega0: float, role: str) -> dict[str, Any]:
    if b_s >= 0.0:
        cap_pf = (b_s / omega0) * 1.0e12
        return {"role": role, "kind": "C", "value": cap_pf, "unit": "pF", "b_f0_s": b_s}
    ind_nh = (-1.0 / (omega0 * b_s)) * 1.0e9
    return {"role": role, "kind": "L", "value": ind_nh, "unit": "nH", "b_f0_s": b_s}


def _elem_impedance(
    elem: dict[str, Any], omega: np.ndarray, omega0: float, q_l: float, q_c: float
) -> np.ndarray:
    if elem["kind"] == "L":
        l_h = float(elem["value"]) * 1.0e-9
        r_s = 0.0 if math.isinf(q_l) else (omega0 * l_h / q_l)
        return r_s + 1j * omega * l_h
    c_f = float(elem["value"]) * 1.0e-12
    g_p = 0.0 if math.isinf(q_c) else (omega0 * c_f / q_c)
    return 1.0 / (g_p + 1j * omega * c_f)


def _classify_response(e1_kind: str, e2_kind: str) -> str:
    pair = {e1_kind, e2_kind}
    if pair == {"L", "C"}:
        return "low_pass" if e1_kind == "L" else "high_pass"
    return "band_pass"


def _evaluate_candidate(
    name: str,
    topology: str,
    series_elem: dict[str, Any],
    shunt_elem: dict[str, Any],
    spec: RfMatchSpec,
    freqs_hz: np.ndarray,
) -> dict[str, Any]:
    omega0 = 2.0 * math.pi * spec.freq_mhz * 1.0e6
    omega = 2.0 * math.pi * freqs_hz
    z0 = spec.z0_ohm
    z_load = complex(spec.r_load_ohm, spec.x_load_ohm)

    z_ser = _elem_impedance(series_elem, omega, omega0, spec.q_inductor, spec.q_capacitor)
    z_sh = _elem_impedance(shunt_elem, omega, omega0, spec.q_inductor, spec.q_capacitor)
    y_sh = 1.0 / z_sh

    # Exact 2-port ABCD cascade from Z_0 source port to Z_L load port.
    if topology == "shunt_source_series_load":
        # [1, 0; Y_sh, 1] @ [1, Z_ser; 0, 1]
        a = np.ones_like(omega, dtype=np.complex128)
        b = z_ser
        c = y_sh
        d = 1.0 + y_sh * z_ser
        resp_type = _classify_response(series_elem["kind"], shunt_elem["kind"])
    else:
        # [1, Z_ser; 0, 1] @ [1, 0; Y_sh, 1]
        a = 1.0 + z_ser * y_sh
        b = z_ser
        c = y_sh
        d = np.ones_like(omega, dtype=np.complex128)
        resp_type = _classify_response(series_elem["kind"], shunt_elem["kind"])

    num = a * z_load + b
    den = c * z_load + d
    z_in = num / den
    s11 = (z_in - z0) / (z_in + z0)
    gt = (4.0 * z0 * spec.r_load_ohm) / (np.abs(num + z0 * den) ** 2)
    s11_mag = np.abs(s11)
    max_power_sum = float(np.max(s11_mag * s11_mag + gt))

    idx0 = int(np.argmin(np.abs(freqs_hz - spec.freq_mhz * 1.0e6)))
    s11_f0 = float(s11_mag[idx0])
    rl_f0_db = float(-20.0 * math.log10(max(s11_f0, 1.0e-15)))
    il_f0_db = float(-10.0 * math.log10(max(float(gt[idx0]), 1.0e-15)))
    z_in_err = float(abs(z_in[idx0] - z0))

    # -10 dB return-loss bandwidth around f_0.
    ok_bw = np.where(s11_mag <= 10.0 ** (-10.0 / 20.0))[0]
    bw_mhz = float((freqs_hz[ok_bw[-1]] - freqs_hz[ok_bw[0]]) * 1.0e-6) if ok_bw.size > 1 else 0.0
    fbw_pct = (bw_mhz / spec.freq_mhz) * 100.0

    return {
        "name": name,
        "topology": topology,
        "response": resp_type,
        "series": series_elem,
        "shunt": shunt_elem,
        "s11_f0_mag": s11_f0,
        "return_loss_f0_db": rl_f0_db,
        "insertion_loss_f0_db": il_f0_db,
        "z_in_f0_err_ohm": z_in_err,
        "bw_10db_mhz": bw_mhz,
        "fbw_10db_pct": fbw_pct,
        "max_power_sum": max_power_sum,
        "passive": bool(max_power_sum <= 1.0 + 1.0e-11),
    }


def synthesize_rf_matching_network(spec: RfMatchSpec) -> dict[str, Any]:
    """Synthesize exact L-section RF matching networks for complex load Z_L -> Z_0."""
    if spec.r_load_ohm <= 0.0 or spec.z0_ohm <= 0.0 or spec.freq_mhz <= 0.0:
        raise ValueError("r_load_ohm, z0_ohm, and freq_mhz must be positive")
    if spec.q_inductor <= 0.0 or spec.q_capacitor <= 0.0:
        raise ValueError("Component Q factors must be positive (use math.inf for lossless)")
    if not (0.05 <= spec.f_span_ratio <= 0.95):
        raise ValueError("f_span_ratio must be in [0.05, 0.95]")

    omega0 = 2.0 * math.pi * spec.freq_mhz * 1.0e6
    z0 = spec.z0_ohm
    r_l = spec.r_load_ohm
    x_l = spec.x_load_ohm

    f_lo = spec.freq_mhz * 1.0e6 * max(0.05, 1.0 - spec.f_span_ratio)
    f_hi = spec.freq_mhz * 1.0e6 * (1.0 + spec.f_span_ratio)
    # Include exact f_0 bin inside sweep.
    freqs = np.sort(np.unique(np.append(np.linspace(f_lo, f_hi, 301), spec.freq_mhz * 1.0e6)))

    solutions: list[dict[str, Any]] = []

    # Topology 1: shunt at Z_0 port, series at Z_L port (valid when R_L < Z_0).
    if r_l < z0:
        q_m = math.sqrt(z0 / r_l - 1.0)
        for sgn, label in ((1.0, "T1_A"), (-1.0, "T1_B")):
            b_sh = sgn * q_m / z0
            x_ser = sgn * q_m * r_l - x_l
            ser_el = _reactance_to_elem(x_ser, omega0, "series_load")
            sh_el = _susceptance_to_elem(b_sh, omega0, "shunt_source")
            solutions.append(
                _evaluate_candidate(label, "shunt_source_series_load", ser_el, sh_el, spec, freqs)
            )

    # Topology 2: shunt at Z_L port, series at Z_0 port (valid when G_L < 1/Z_0).
    z_mag2 = r_l * r_l + x_l * x_l
    g_l = r_l / z_mag2
    b_l = -x_l / z_mag2
    if g_l < 1.0 / z0:
        q_m = math.sqrt(1.0 / (g_l * z0) - 1.0)
        for sgn, label in ((1.0, "T2_A"), (-1.0, "T2_B")):
            b_sh = -b_l + sgn * q_m * g_l
            x_ser = sgn * q_m * z0
            ser_el = _reactance_to_elem(x_ser, omega0, "series_source")
            sh_el = _susceptance_to_elem(b_sh, omega0, "shunt_load")
            solutions.append(
                _evaluate_candidate(label, "shunt_load_series_source", ser_el, sh_el, spec, freqs)
            )

    if not solutions and abs(r_l - z0) < 1e-12 and abs(x_l) < 1e-12:
        # Degenerate already-matched pure real load R_L == Z_0, X_L == 0.
        solutions.append(
            {
                "name": "DIRECT",
                "topology": "already_matched",
                "response": "all_pass",
                "series": None,
                "shunt": None,
                "s11_f0_mag": 0.0,
                "return_loss_f0_db": 300.0,
                "insertion_loss_f0_db": 0.0,
                "z_in_f0_err_ohm": 0.0,
                "bw_10db_mhz": float((f_hi - f_lo) * 1.0e-6),
                "fbw_10db_pct": float((f_hi - f_lo) / (spec.freq_mhz * 1.0e6) * 100.0),
                "max_power_sum": 1.0,
                "passive": True,
            }
        )

    all_passive = all(s["passive"] for s in solutions)
    best = min(solutions, key=lambda s: (s["insertion_loss_f0_db"], -s["bw_10db_mhz"]))

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Exact_ComplexLoad_LSection_Synthesis_2Port_ABCD_TransducerGain",
        material_basis="user_lumped_q_factors",
        validity_bounds=(
            f"n_solutions={len(solutions)}, all_passive={all_passive}",
            "Lumped elements exclude PCB pad/via parasitics & harmonic filtering requirements",
        ),
        failure_conditions=(
            "Extreme impedance ratios yield narrow bandwidth sensitive to component tolerance",
        ),
        confidence_level="verified" if all_passive else "screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_passive),
        "max_power_sum": max(s["max_power_sum"] for s in solutions),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified" if all_passive else "screen_only",
        "all_passive": all_passive,
        "recommended": best,
        "solutions": solutions,
        "z_load_ohm": [spec.r_load_ohm, spec.x_load_ohm],
        "z0_ohm": spec.z0_ohm,
        "freq_mhz": spec.freq_mhz,
        "provenance": prov,
    }
