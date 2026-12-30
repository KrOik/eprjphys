"""High-speed channel insertion-loss budget decomposition & laminate tier selector.

Decomposes total channel insertion loss at ``f_nyq_ghz`` into additive components:
- ``conductor_smooth_db`` (DC + skin-effect attenuation)
- ``roughness_penalty_db`` (reusing ``foil_ac_2d.compute_roughness_factor``)
- ``dielectric_db`` (proportional to ``f * sqrt(er) * tan_d``)
- ``via_and_connector_db``
- ``mismatch_return_db`` (``-10*log10(1 - |Gamma|^2)``)

Also compares all 4 generic laminate tiers (``standard_fr4``, ``mid_loss``,
``low_loss``, ``ultra_low_loss``) with zero vendor/trademark names.
"""

from __future__ import annotations

import math
from typing import Any

from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.foil_ac_2d import compute_roughness_factor
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299_792_458.0
MU0_H_M = 4.0e-7 * math.pi
NP_TO_DB = 20.0 / math.log(10.0)

LAMINATE_TIERS: dict[str, dict[str, Any]] = {
    "standard_fr4": {"er": 4.3, "tan_d": 0.020, "roughness": "standard_ed"},
    "mid_loss": {"er": 3.8, "tan_d": 0.010, "roughness": "standard_ed"},
    "low_loss": {"er": 3.5, "tan_d": 0.004, "roughness": "hvlp"},
    "ultra_low_loss": {"er": 3.2, "tan_d": 0.002, "roughness": "hvlp"},
}


def _compute_tier_loss(
    *,
    tier_key: str,
    length_m: float,
    width_m: float,
    thickness_m: float,
    z0_ohm: float,
    z_actual_ohm: float,
    f_hz: float,
    roughness_model: str,
    n_vias: int,
    loss_per_via_db: float,
    connector_loss_db: float,
    budget_db: float,
    ambient_c: float,
) -> dict[str, Any]:
    props = LAMINATE_TIERS[tier_key]
    er = float(props["er"])
    tan_d = float(props["tan_d"])
    rough_preset = str(props["roughness"])

    rho = float(copper_resistivity(ambient_c))
    sigma = 1.0 / rho
    r_dc = 1.0 / (sigma * width_m * thickness_m)
    delta = 1.0 / math.sqrt(math.pi * f_hz * MU0_H_M * sigma)
    r_skin = 1.0 / (sigma * delta * 2.0 * (width_m + thickness_m))
    r_smooth = math.hypot(r_dc, r_skin)

    k_rough, _ = compute_roughness_factor(
        f_hz, rho, roughness_model=roughness_model, roughness=rough_preset
    )
    r_rough_delta = r_smooth * (k_rough - 1.0)

    alpha_smooth_np_m = r_smooth / (2.0 * z_actual_ohm)
    alpha_rough_np_m = r_rough_delta / (2.0 * z_actual_ohm)
    alpha_diel_np_m = (math.pi * f_hz * math.sqrt(er) * tan_d) / C0_M_S

    conductor_smooth_db = alpha_smooth_np_m * length_m * NP_TO_DB
    roughness_penalty_db = alpha_rough_np_m * length_m * NP_TO_DB
    dielectric_db = alpha_diel_np_m * length_m * NP_TO_DB
    via_and_conn_db = float(n_vias) * float(loss_per_via_db) + float(connector_loss_db)

    gamma = (z_actual_ohm - z0_ohm) / (z_actual_ohm + z0_ohm)
    mismatch_db = -10.0 * math.log10(max(1.0 - gamma * gamma, 1.0e-12))

    total_loss_db = (
        conductor_smooth_db + roughness_penalty_db + dielectric_db + via_and_conn_db + mismatch_db
    )
    margin_db = budget_db - total_loss_db
    return {
        "tier": tier_key,
        "er": er,
        "tan_d": tan_d,
        "roughness_preset": rough_preset,
        "roughness_factor": float(k_rough),
        "conductor_smooth_db": float(conductor_smooth_db),
        "roughness_penalty_db": float(roughness_penalty_db),
        "dielectric_db": float(dielectric_db),
        "via_and_connector_db": float(via_and_conn_db),
        "mismatch_return_db": float(mismatch_db),
        "total_loss_db": float(total_loss_db),
        "margin_db": float(margin_db),
        "passed": bool(total_loss_db <= budget_db),
    }


def evaluate_channel_loss_budget(
    *,
    length_mm: float = 150.0,
    width_mm: float = 0.15,
    thickness_mm: float = 0.035,
    z0_ohm: float = 50.0,
    z_actual_ohm: float = 50.0,
    f_nyq_ghz: float = 5.0,
    laminate_tier: str = "standard_fr4",
    roughness_model: str = "huray",
    n_vias: int = 2,
    loss_per_via_db: float = 0.35,
    connector_loss_db: float = 1.0,
    budget_db: float = 12.0,
    ambient_c: float = 25.0,
) -> dict[str, Any]:
    """Decompose high-speed channel insertion loss and recommend minimum laminate tier."""
    tier_key = str(laminate_tier or "standard_fr4").strip().lower()
    if tier_key not in LAMINATE_TIERS:
        raise ValueError(
            f"Unknown laminate_tier {laminate_tier!r}; expected {sorted(LAMINATE_TIERS)}"
        )
    len_m = validate_positive_finite(length_mm, "length_mm") * 1.0e-3
    w_m = validate_positive_finite(width_mm, "width_mm") * 1.0e-3
    t_m = validate_positive_finite(thickness_mm, "thickness_mm") * 1.0e-3
    z0 = validate_positive_finite(z0_ohm, "z0_ohm")
    z_act = validate_positive_finite(z_actual_ohm, "z_actual_ohm")
    f_hz = validate_positive_finite(f_nyq_ghz, "f_nyq_ghz") * 1.0e9
    budget = validate_positive_finite(budget_db, "budget_db")
    if n_vias < 0:
        raise ValueError("n_vias must be >= 0")

    tier_order = ("standard_fr4", "mid_loss", "low_loss", "ultra_low_loss")
    comparisons = [
        _compute_tier_loss(
            tier_key=tk,
            length_m=len_m,
            width_m=w_m,
            thickness_m=t_m,
            z0_ohm=z0,
            z_actual_ohm=z_act,
            f_hz=f_hz,
            roughness_model=roughness_model,
            n_vias=n_vias,
            loss_per_via_db=loss_per_via_db,
            connector_loss_db=connector_loss_db,
            budget_db=budget,
            ambient_c=ambient_c,
        )
        for tk in tier_order
    ]
    selected = next(row for row in comparisons if row["tier"] == tier_key)
    passing = [row["tier"] for row in comparisons if row["passed"]]
    recommended = passing[0] if passing else "requires_redriver_or_shorter_channel"

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="RLGC_Attenuation_plus_Foil_Roughness_and_Mismatch_Loss_Budget",
        material_basis="generic_laminate_tier_preset",
        validity_bounds=(
            f"laminate_tier={tier_key}, roughness_model={roughness_model}, f_nyq={f_nyq_ghz} GHz",
            "Assumes uniform single-ended/half-diff line with lumped via/connector terms",
        ),
        failure_conditions=(
            "Severe via stub resonance or modal skew notches exceed simple lump loss",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "length_mm": float(length_mm),
        "f_nyq_ghz": float(f_nyq_ghz),
        "budget_db": float(budget),
        "recommended_tier": recommended,
        **selected,
        "tier_comparisons": comparisons,
        "provenance": provenance,
    }


__all__ = ["LAMINATE_TIERS", "evaluate_channel_loss_budget"]
