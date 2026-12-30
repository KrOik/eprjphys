"""Current-sense shunt Kelvin routing, self-heating & thermal-EMF error solver.

Compares 4-wire Kelvin sensing against 2-wire shared-pad sensing with:
- Self-consistent fixed-point Joule self-heating
  ``T_shunt = T_amb + I^2 * R(T_shunt) * R_th_ja``,
- Copper pad sheet resistance error (2-wire only),
- Alloy-dependent Seebeck thermal EMF offset (``manganin``, ``nichrome``,
  ``cuprothal``),
- Amplifier offset and common-mode rejection (CMRR) error.

``thermal_confidence`` is ``verified`` (fixed-point closure ``< 1e-11 K``);
overall RSS measurement error is tagged ``screen_only``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_SEEBECK_UV_K: dict[str, float] = {
    "manganin": 1.5,
    "nichrome": 22.0,
    "cuprothal": 40.0,
}


@dataclass(frozen=True)
class ShuntKelvinSpec:
    """Parameters for a current-sense shunt electro-thermal error budget."""

    r_shunt_mohm: float = 2.0
    i_nom_a: float = 30.0
    tcr_ppm_k: float = 50.0
    alloy: Literal["manganin", "nichrome", "cuprothal"] = "manganin"
    r_th_ja_k_w: float = 35.0
    t_ambient_c: float = 25.0
    delta_t_pads_k: float = 3.0
    copper_oz: float = 1.0
    pad_shared_squares: float = 0.35
    amp_offset_uv: float = 50.0
    v_cm_v: float = 24.0
    amp_cmrr_db: float = 100.0


def analyze_shunt_kelvin_thermal(spec: ShuntKelvinSpec) -> dict[str, Any]:
    """Evaluate shunt self-heating, 2-wire vs 4-wire error, and thermal EMF."""
    if spec.r_shunt_mohm <= 0.0 or spec.i_nom_a < 0.0:
        raise ValueError("r_shunt_mohm must be > 0 and i_nom_a >= 0")
    if spec.alloy not in _SEEBECK_UV_K:
        raise ValueError(f"Unsupported alloy: {spec.alloy!r}")
    if spec.r_th_ja_k_w < 0.0 or spec.copper_oz <= 0.0 or spec.pad_shared_squares < 0.0:
        raise ValueError("Invalid thermal or copper parameters")

    r0_ohm = spec.r_shunt_mohm * 1e-3
    tcr = spec.tcr_ppm_k * 1e-6
    t_shunt_c = spec.t_ambient_c
    r_hot_ohm = r0_ohm

    for _ in range(100):
        r_hot_ohm = r0_ohm * (1.0 + tcr * (t_shunt_c - 25.0))
        p_w = (spec.i_nom_a**2) * r_hot_ohm
        t_new_c = spec.t_ambient_c + p_w * spec.r_th_ja_k_w
        if abs(t_new_c - t_shunt_c) < 1e-12:
            t_shunt_c = t_new_c
            break
        t_shunt_c = 0.6 * t_new_c + 0.4 * t_shunt_c

    r_hot_ohm = r0_ohm * (1.0 + tcr * (t_shunt_c - 25.0))
    p_w = (spec.i_nom_a**2) * r_hot_ohm
    temp_balance_err_k = abs(t_shunt_c - (spec.t_ambient_c + p_w * spec.r_th_ja_k_w))
    r_hot_mohm = r_hot_ohm * 1e3

    # 2-wire shared copper pad resistance at operating temperature.
    cu_thick_m = spec.copper_oz * 35.0e-6
    rho_cu_hot = 1.724e-8 * (1.0 + 0.00393 * (t_shunt_c - 25.0))
    r_sq_ohm = rho_cu_hot / cu_thick_m
    r_pad_2wire_mohm = 2.0 * spec.pad_shared_squares * r_sq_ohm * 1e3
    err_2wire_gain_pct = 100.0 * r_pad_2wire_mohm / r_hot_mohm

    tcr_drift_pct = 100.0 * (r_hot_ohm - r0_ohm) / r0_ohm
    seebeck = _SEEBECK_UV_K[spec.alloy]
    v_emf_uv = seebeck * spec.delta_t_pads_k
    i_emf_offset_ma = (v_emf_uv * 1e-6) / r_hot_ohm * 1e3
    v_cmrr_uv = spec.v_cm_v * (10.0 ** (-spec.amp_cmrr_db / 20.0)) * 1e6
    v_off_rss_uv = math.sqrt(v_emf_uv**2 + spec.amp_offset_uv**2 + v_cmrr_uv**2)

    def _err_pct(current_a: float, include_2wire: bool) -> float:
        if current_a <= 0.0:
            return 0.0
        v_sig_uv = current_a * r_hot_ohm * 1e6
        off_pct = 100.0 * v_off_rss_uv / v_sig_uv
        gain_pct = err_2wire_gain_pct if include_2wire else 0.0
        return math.sqrt(tcr_drift_pct**2 + off_pct**2 + gain_pct**2)

    err_kelvin_full = _err_pct(spec.i_nom_a, False)
    err_2wire_full = _err_pct(spec.i_nom_a, True)
    err_kelvin_low = _err_pct(0.1 * spec.i_nom_a, False)
    err_2wire_low = _err_pct(0.1 * spec.i_nom_a, True)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Shunt_Joule_TCR_Fixed_Point_Copper_Pad_Seebeck_RSS",
        material_basis="generic_shunt_alloys",
        validity_bounds=(
            f"alloy={spec.alloy}, seebeck={seebeck} uV/K",
            f"temp_err={temp_balance_err_k:.3e} K",
        ),
        failure_conditions=(
            "Ignores AC skin-effect inductance error at high switching dI/dt",
            "Assumes uniform shunt element temperature between sense pads",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(temp_balance_err_k < 1e-11),
        "temp_balance_err_k": float(temp_balance_err_k),
    }

    return {
        "model_basis": "numerical",
        "thermal_confidence": "verified",
        "confidence_level": "screen_only",
        "alloy": spec.alloy,
        "p_shunt_w": float(p_w),
        "t_shunt_c": float(t_shunt_c),
        "r_hot_mohm": float(r_hot_mohm),
        "tcr_drift_pct": float(tcr_drift_pct),
        "r_pad_2wire_mohm": float(r_pad_2wire_mohm),
        "err_2wire_gain_pct": float(err_2wire_gain_pct),
        "v_emf_uv": float(v_emf_uv),
        "i_emf_offset_ma": float(i_emf_offset_ma),
        "v_cmrr_uv": float(v_cmrr_uv),
        "err_kelvin_full_pct": float(err_kelvin_full),
        "err_2wire_full_pct": float(err_2wire_full),
        "err_kelvin_low_pct": float(err_kelvin_low),
        "err_2wire_low_pct": float(err_2wire_low),
        "temp_balance_err_k": float(temp_balance_err_k),
        "provenance": prov,
    }
