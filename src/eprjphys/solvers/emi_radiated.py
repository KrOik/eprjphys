"""Far-field radiated EMI dipole/loop screening against CISPR 32 and FCC Part 15 limits.

Strictly analytical electrically-small screening models (``model_basis="analytical"``,
``confidence_level="screen_only"``); does not replace full-wave EMC or chamber testing.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np

from eprjphys.solvers.diff_mode_conversion import (
    board_diff_pair_mode_conversion,
    solve_diff_mode_conversion,
)
from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299792458.0

EmiStandard = Literal[
    "cispr32_class_b_3m",
    "cispr32_class_a_3m",
    "cispr32_class_b_10m",
    "fcc_part15_class_b_3m",
]


def cispr32_limit_dbuv_m(
    f_hz: Sequence[float] | np.ndarray,
    *,
    standard: EmiStandard = "cispr32_class_b_3m",
) -> np.ndarray:
    """Return piecewise regulatory radiated emission limit (dBuV/m) at ``f_hz``."""
    f = np.asarray(f_hz, dtype=float)
    if standard == "cispr32_class_b_3m":
        return np.where(f < 230.0e6, 40.0, np.where(f < 1.0e9, 47.0, 54.0))
    if standard == "cispr32_class_a_3m":
        return np.where(f < 230.0e6, 50.0, np.where(f < 1.0e9, 57.0, 60.0))
    if standard == "cispr32_class_b_10m":
        return np.where(f < 230.0e6, 30.0, np.where(f < 1.0e9, 37.0, 44.0))
    if standard == "fcc_part15_class_b_3m":
        return np.where(
            f < 88.0e6,
            40.0,
            np.where(f < 216.0e6, 43.5, np.where(f < 960.0e6, 46.0, 54.0)),
        )
    raise ValueError(f"Unsupported EMI standard: {standard!r}")


def _to_dbuv_m(e_v_m: np.ndarray) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(e_v_m * 1.0e6, 1.0e-30))


def compute_dm_loop_field_dbuv_m(
    f_hz: Sequence[float] | np.ndarray,
    current_a: Sequence[float] | np.ndarray | float,
    loop_area_mm2: float,
    *,
    distance_m: float = 3.0,
    ground_reflection: bool = True,
) -> np.ndarray:
    """Maximum far-field E-field (dBuV/m) of an electrically small differential-mode loop."""
    f = np.asarray(f_hz, dtype=float)
    i_a = np.asarray(current_a, dtype=float)
    area_m2 = validate_positive_finite(loop_area_mm2, "loop_area_mm2") * 1.0e-6
    r_m = validate_positive_finite(distance_m, "distance_m")
    g_ref = 2.0 if ground_reflection else 1.0
    e_v_m = g_ref * 1.316e-14 * np.abs(i_a) * (f * f) * area_m2 / r_m
    return _to_dbuv_m(e_v_m)


def compute_cm_dipole_field_dbuv_m(
    f_hz: Sequence[float] | np.ndarray,
    current_a: Sequence[float] | np.ndarray | float,
    length_mm: float,
    *,
    distance_m: float = 3.0,
    ground_reflection: bool = True,
) -> np.ndarray:
    """Maximum far-field E-field (dBuV/m) of an electrically small common-mode dipole/cable."""
    f = np.asarray(f_hz, dtype=float)
    i_a = np.asarray(current_a, dtype=float)
    len_m = validate_positive_finite(length_mm, "length_mm") * 1.0e-3
    r_m = validate_positive_finite(distance_m, "distance_m")
    g_ref = 2.0 if ground_reflection else 1.0
    e_v_m = g_ref * 1.257e-6 * np.abs(i_a) * f * len_m / r_m
    return _to_dbuv_m(e_v_m)


def _assemble_emi_screening(
    f_hz: np.ndarray,
    s_cd21_mag: np.ndarray,
    *,
    diff_voltage_v: float,
    z_diff_ohm: float,
    cable_length_mm: float,
    loop_area_mm2: float,
    z_cm_rad_ohm: float,
    standard: EmiStandard,
    distance_m: float,
    ground_reflection: bool,
    skew_ps: float | None = None,
) -> dict[str, Any]:
    i_dm = diff_voltage_v / z_diff_ohm
    i_cm = s_cd21_mag * diff_voltage_v / z_cm_rad_ohm

    e_dm_db = compute_dm_loop_field_dbuv_m(
        f_hz, i_dm, loop_area_mm2, distance_m=distance_m, ground_reflection=ground_reflection
    )
    e_cm_db = compute_cm_dipole_field_dbuv_m(
        f_hz, i_cm, cable_length_mm, distance_m=distance_m, ground_reflection=ground_reflection
    )
    e_dm_lin = 10.0 ** (e_dm_db / 20.0)
    e_cm_lin = 10.0 ** (e_cm_db / 20.0)
    e_tot_db = 20.0 * np.log10(np.maximum(np.hypot(e_dm_lin, e_cm_lin), 1.0e-30))

    limits_db = cispr32_limit_dbuv_m(f_hz, standard=standard)
    margins_db = limits_db - e_tot_db
    worst_idx = int(np.argmin(margins_db))
    worst_margin_db = float(margins_db[worst_idx])
    compliant = worst_margin_db >= 0.0

    # Electrically-small warning when max dimension > lambda / 6.
    max_dim_m = max(cable_length_mm * 1.0e-3, math.sqrt(loop_area_mm2 * 1.0e-6))
    min_lambda_m = C0_M_S / float(np.max(f_hz))
    electrically_small_ok = max_dim_m <= (min_lambda_m / 6.0)

    max_compliant_skew_ps: float | None = None
    if skew_ps is not None and skew_ps > 0.0:
        cm_margin_worst = float(limits_db[worst_idx] - e_cm_db[worst_idx])
        max_compliant_skew_ps = float(skew_ps * (10.0 ** (cm_margin_worst / 20.0)))

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Far-field electrically-small DM loop + CM dipole analytical bound "
            "coupled with mixed-mode |S_cd21(f)|"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"standard={standard}, distance_m={distance_m}, ground_reflection={ground_reflection}",
            f"electrically_small_ok={electrically_small_ok} (max_dim <= lambda/6)",
            "Early pre-compliance screening only; does not replace EMC chamber testing",
        ),
        failure_conditions=(
            "Electrically large cables/loops (> lambda/6) exhibiting standing-wave resonances",
            "Enclosure shielding, ferrites, or complex near-field coupling neglected",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "passed": bool(compliant),
        "compliant": bool(compliant),
        "standard": standard,
        "distance_m": float(distance_m),
        "ground_reflection": bool(ground_reflection),
        "frequency_hz": f_hz.tolist(),
        "e_dm_dbuv_m": e_dm_db.tolist(),
        "e_cm_dbuv_m": e_cm_db.tolist(),
        "e_total_dbuv_m": e_tot_db.tolist(),
        "limit_dbuv_m": limits_db.tolist(),
        "margin_db": margins_db.tolist(),
        "worst_margin_db": worst_margin_db,
        "worst_freq_hz": float(f_hz[worst_idx]),
        "worst_e_total_dbuv_m": float(e_tot_db[worst_idx]),
        "worst_e_cm_dbuv_m": float(e_cm_db[worst_idx]),
        "worst_e_dm_dbuv_m": float(e_dm_db[worst_idx]),
        "electrically_small_ok": bool(electrically_small_ok),
        "max_compliant_skew_ps": max_compliant_skew_ps,
        "provenance": provenance,
    }


def screen_diff_pair_radiated_emi(
    f_hz: Sequence[float] | np.ndarray,
    *,
    diff_voltage_v: float = 0.4,
    z_diff_ohm: float = 100.0,
    skew_ps: float = 5.0,
    cap_mismatch_ff: float = 0.0,
    cable_length_mm: float = 150.0,
    loop_area_mm2: float = 20.0,
    z_cm_rad_ohm: float = 150.0,
    standard: EmiStandard = "cispr32_class_b_3m",
    distance_m: float = 3.0,
    ground_reflection: bool = True,
) -> dict[str, Any]:
    """Screen far-field radiated EMI from a differential pair using mixed-mode |S_cd21|."""
    validate_positive_finite(diff_voltage_v, "diff_voltage_v")
    validate_positive_finite(z_diff_ohm, "z_diff_ohm")
    validate_positive_finite(z_cm_rad_ohm, "z_cm_rad_ohm")
    f_arr = np.asarray(f_hz, dtype=float)
    dm = solve_diff_mode_conversion(
        f_arr,
        z_diff_ohm=z_diff_ohm,
        skew_ps=skew_ps,
        cap_mismatch_ff=cap_mismatch_ff,
    )
    out = _assemble_emi_screening(
        np.asarray(dm["frequency_hz"], dtype=float),
        np.asarray(dm["s_cd21_mag"], dtype=float),
        diff_voltage_v=diff_voltage_v,
        z_diff_ohm=z_diff_ohm,
        cable_length_mm=cable_length_mm,
        loop_area_mm2=loop_area_mm2,
        z_cm_rad_ohm=z_cm_rad_ohm,
        standard=standard,
        distance_m=distance_m,
        ground_reflection=ground_reflection,
        skew_ps=skew_ps,
    )
    out["skew_ps"] = float(skew_ps)
    return out


def board_emi_radiated_screening(
    board: Any,
    *,
    pos_net: str,
    neg_net: str,
    diff_voltage_v: float = 0.4,
    z_diff_ohm: float = 100.0,
    cable_length_mm: float = 150.0,
    loop_area_mm2: float = 20.0,
    z_cm_rad_ohm: float = 150.0,
    standard: EmiStandard = "cispr32_class_b_3m",
    distance_m: float = 3.0,
    ground_reflection: bool = True,
    f_min_hz: float = 30.0e6,
    f_max_hz: float = 1.0e9,
    n_points: int = 80,
) -> dict[str, Any]:
    """Screen board-level differential-pair radiated EMI against CISPR 32 / FCC limits."""
    dm = board_diff_pair_mode_conversion(
        board,
        pos_net,
        neg_net,
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
    )
    out = _assemble_emi_screening(
        np.asarray(dm["frequency_hz"], dtype=float),
        np.asarray(dm["s_cd21_mag"], dtype=float),
        diff_voltage_v=diff_voltage_v,
        z_diff_ohm=z_diff_ohm,
        cable_length_mm=cable_length_mm,
        loop_area_mm2=loop_area_mm2,
        z_cm_rad_ohm=z_cm_rad_ohm,
        standard=standard,
        distance_m=distance_m,
        ground_reflection=ground_reflection,
        skew_ps=float(dm.get("skew_ps", 0.0) or 0.0),
    )
    out["board_name"] = str(getattr(board, "name", ""))
    out["pos_net"] = pos_net
    out["neg_net"] = neg_net
    out["skew_ps"] = float(dm.get("skew_ps", 0.0) or 0.0)
    return out


__all__ = [
    "board_emi_radiated_screening",
    "cispr32_limit_dbuv_m",
    "compute_cm_dipole_field_dbuv_m",
    "compute_dm_loop_field_dbuv_m",
    "screen_diff_pair_radiated_emi",
]
