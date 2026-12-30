"""Multi-mechanism electronics reliability acceleration & lifetime derating solver.

Implements standard physics-of-failure acceleration models:
- Arrhenius thermal wear-out acceleration (exact Boltzmann constant ``k_B``).
- Black's equation for copper/metal interconnect electromigration (EM) MTTF ratio.
- Norris-Landzberg modified Coffin-Manson solder-joint thermal cycling acceleration.
- Empirical electrolytic capacitor 10 C halving lifetime rule (clearly tagged).
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

K_BOLTZMANN_EV_K = 8.617333262e-5


def _c_to_k(temp_c: float, name: str) -> float:
    tk = float(temp_c) + 273.15
    if not (math.isfinite(tk) and tk > 0.0):
        raise ValueError(f"{name} must be finite and > -273.15 C")
    return tk


def arrhenius_acceleration_factor(
    t_use_c: float,
    t_stress_c: float,
    *,
    e_a_ev: float = 0.70,
) -> float:
    """Exact Arrhenius thermal acceleration factor AF = exp((Ea/kB)*(1/T_use - 1/T_stress))."""
    tu = _c_to_k(t_use_c, "t_use_c")
    ts = _c_to_k(t_stress_c, "t_stress_c")
    ea = validate_positive_finite(e_a_ev, "e_a_ev")
    exponent = (ea / K_BOLTZMANN_EV_K) * (1.0 / tu - 1.0 / ts)
    if exponent > 700.0:
        return float("inf")
    return float(math.exp(exponent))


def blacks_law_em_life_ratio(
    j_use_a_mm2: float,
    t_use_c: float,
    j_ref_a_mm2: float,
    t_ref_c: float,
    *,
    n_exp: float = 2.0,
    e_a_ev: float = 0.90,
) -> float:
    """Black's Law electromigration lifetime ratio MTTF_use / MTTF_ref."""
    ju = validate_positive_finite(j_use_a_mm2, "j_use_a_mm2")
    jr = validate_positive_finite(j_ref_a_mm2, "j_ref_a_mm2")
    n = validate_positive_finite(n_exp, "n_exp")
    af_t = arrhenius_acceleration_factor(t_use_c, t_ref_c, e_a_ev=e_a_ev)
    return float(((jr / ju) ** n) * af_t)


def norris_landzberg_acceleration_factor(
    dt_use_k: float,
    t_max_use_c: float,
    freq_use_cph: float,
    dt_test_k: float,
    t_max_test_c: float,
    freq_test_cph: float,
    *,
    m_exp: float = 1.9,
    n_exp: float = 1.0 / 3.0,
    e_a_over_kb_k: float = 1414.0,
) -> float:
    """Norris-Landzberg modified Coffin-Manson solder-joint cycling acceleration factor."""
    dt_u = validate_positive_finite(dt_use_k, "dt_use_k")
    dt_t = validate_positive_finite(dt_test_k, "dt_test_k")
    f_u = validate_positive_finite(freq_use_cph, "freq_use_cph")
    f_t = validate_positive_finite(freq_test_cph, "freq_test_cph")
    tm_u = _c_to_k(t_max_use_c, "t_max_use_c")
    tm_t = _c_to_k(t_max_test_c, "t_max_test_c")

    term_dt = (dt_t / dt_u) ** float(m_exp)
    term_f = (f_u / f_t) ** float(n_exp)
    term_t = math.exp(float(e_a_over_kb_k) * (1.0 / tm_u - 1.0 / tm_t))
    return float(term_dt * term_f * term_t)


def electrolytic_cap_life_hours(
    base_life_hours: float,
    t_rated_c: float,
    t_operating_c: float,
    *,
    delta_t_doubling_k: float = 10.0,
) -> float:
    """Empirical electrolytic capacitor 10 C halving lifetime estimate (hours)."""
    l0 = validate_positive_finite(base_life_hours, "base_life_hours")
    dt_d = validate_positive_finite(delta_t_doubling_k, "delta_t_doubling_k")
    return float(l0 * (2.0 ** ((float(t_rated_c) - float(t_operating_c)) / dt_d)))


def evaluate_reliability_budget(
    *,
    tj_use_c: float = 85.0,
    tj_rated_c: float = 125.0,
    ic_base_life_hours: float = 50_000.0,
    ic_e_a_ev: float = 0.70,
    cap_temp_c: float = 65.0,
    cap_rated_c: float = 105.0,
    cap_base_hours: float = 5_000.0,
    trace_j_use_a_mm2: float = 150.0,
    trace_j_ref_a_mm2: float = 300.0,
    trace_temp_c: float = 75.0,
    target_life_hours: float = 40_000.0,
) -> dict[str, Any]:
    """Evaluate multi-mechanism reliability lifetime budget & identify limiting mechanism."""
    ic_af = arrhenius_acceleration_factor(tj_use_c, tj_rated_c, e_a_ev=ic_e_a_ev)
    ic_life_h = ic_base_life_hours * ic_af
    cap_life_h = electrolytic_cap_life_hours(cap_base_hours, cap_rated_c, cap_temp_c)
    em_ratio = blacks_law_em_life_ratio(
        trace_j_use_a_mm2, trace_temp_c, trace_j_ref_a_mm2, 105.0
    )
    em_life_h = ic_base_life_hours * em_ratio

    mechanisms = {
        "ic_arrhenius": ic_life_h,
        "electrolytic_cap": cap_life_h,
        "copper_electromigration": em_life_h,
    }
    limiting = min(mechanisms, key=lambda k: mechanisms[k])
    min_life_h = float(mechanisms[limiting])
    target = validate_positive_finite(target_life_hours, "target_life_hours")

    provenance = PhysicsProvenance(
        model_basis="empirical",
        governing_equation="Arrhenius_plus_Blacks_Law_plus_10C_Cap_Rule",
        material_basis="nominal_assumed",
        validity_bounds=(
            f"tj_use={tj_use_c} C, cap_temp={cap_temp_c} C, target={target:.0f} h",
            "Screening acceleration factors; qualify mission profile per JEDEC/IPC standards",
        ),
        failure_conditions=(
            "Humidity/corrosion (Peck), mechanical shock, or ripple self-heating excluded",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "limiting_mechanism": limiting,
        "min_life_hours": min_life_h,
        "target_life_hours": target,
        "life_margin_ratio": min_life_h / target,
        "passed": bool(min_life_h >= target),
        "mechanisms_hours": mechanisms,
        "ic_arrhenius_af": ic_af,
        "em_life_ratio_vs_ref": em_ratio,
        "provenance": provenance,
    }


__all__ = [
    "arrhenius_acceleration_factor",
    "blacks_law_em_life_ratio",
    "electrolytic_cap_life_hours",
    "evaluate_reliability_budget",
    "norris_landzberg_acceleration_factor",
]
