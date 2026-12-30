"""Tests for MLCC DC-bias/temperature derating, SRF shift, and board capacitor audit."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.mlcc_derating import (
    MlccSpec,
    board_mlcc_derating_audit,
    board_pdn_derated_bank_study,
    evaluate_derated_pdn_bank,
    evaluate_mlcc_operating_point,
    mlcc_dc_bias_factor,
    mlcc_impedance_curve,
    mlcc_temp_factor,
)


def test_mlcc_dc_bias_dielectric_and_package_monotonicity() -> None:
    assert mlcc_dc_bias_factor(8.0, 10.0, dielectric="C0G") == 1.0
    assert mlcc_dc_bias_factor(0.0, 10.0, dielectric="X7R") == 1.0

    f_c0g = mlcc_dc_bias_factor(5.0, 10.0, dielectric="C0G", package="0603")
    f_x7r = mlcc_dc_bias_factor(5.0, 10.0, dielectric="X7R", package="0603")
    f_x5r = mlcc_dc_bias_factor(5.0, 10.0, dielectric="X5R", package="0603")
    f_x6s = mlcc_dc_bias_factor(5.0, 10.0, dielectric="X6S", package="0603")
    f_y5v = mlcc_dc_bias_factor(5.0, 10.0, dielectric="Y5V", package="0603")
    assert f_c0g > f_x7r > f_x5r > f_x6s > f_y5v > 0.0

    # Strict monotonic rolloff with DC bias
    vals = [mlcc_dc_bias_factor(v, 10.0, dielectric="X5R") for v in (0.0, 2.0, 5.0, 8.0, 10.0)]
    assert all(a > b for a, b in zip(vals[:-1], vals[1:], strict=True))

    # Smaller package (thinner dielectric layers) derates more strongly
    assert mlcc_dc_bias_factor(5.0, 10.0, dielectric="X7R", package="0402") < (
        mlcc_dc_bias_factor(5.0, 10.0, dielectric="X7R", package="1206")
    )
    assert mlcc_temp_factor(25.0, dielectric="X7R") == 1.0
    assert 0.85 <= mlcc_temp_factor(125.0, dielectric="X7R") <= 1.0


def test_mlcc_srf_shift_impedance_passivity_and_derating_flags() -> None:
    spec = MlccSpec("C1", nominal_c_f=10.0e-6, rated_v=10.0, dielectric="X5R", package="0402")
    op = evaluate_mlcc_operating_point(spec, v_dc_v=5.0, temp_c=65.0)
    assert op["confidence_level"] == "screen_only"
    assert op["effective_c_f"] < spec.nominal_c_f
    assert op["srf_effective_hz"] > op["srf_nominal_hz"]
    assert op["passed"] is True

    over = evaluate_mlcc_operating_point(spec, v_dc_v=9.0, temp_c=65.0, max_voltage_ratio=0.8)
    assert over["exceeds_derating_limit"] is True
    assert over["over_rated_voltage"] is False
    assert over["passed"] is False

    curve = mlcc_impedance_curve(spec, np.geomspace(1.0e4, 1.0e8, 40), v_dc_v=5.0, temp_c=65.0)
    assert curve["passivity_ok"] is True
    assert math.isfinite(float(np.min(np.abs(curve["z_effective"]))))


def test_board_mlcc_derating_audit_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_mlcc_derating_audit(board, {"+5V": 5.0, "3V3": 3.3}, temp_c=75.0)
    assert res["board_name"] == board.name
    assert res["confidence_level"] == "screen_only"
    assert res["cap_count"] >= 1
    assert any(
        s["effective_total_uf"] < s["nominal_total_uf"] for s in res["rail_summary"].values()
    )

    bank = board_pdn_derated_bank_study(board, "+5V", 5.0, temp_c=75.0, n_points=64)
    assert bank["cap_count"] >= 1
    assert bank["passivity_ok"] is True
    assert bank["worst_z_increase_pct"] > 0.0

    # Multi-value parallel bank shows anti-resonance shift under DC bias.
    pair = [
        MlccSpec("C_bulk", 10.0e-6, 10.0, "X5R", "0805"),
        MlccSpec("C_hf", 100.0e-9, 10.0, "X7R", "0402"),
    ]
    res_pair = evaluate_derated_pdn_bank(
        pair, np.geomspace(1.0e5, 2.0e8, 120), v_dc_v=6.0, temp_c=85.0
    )
    assert res_pair["passivity_ok"] is True
    assert res_pair["worst_z_increase_pct"] > 0.0


def test_mlcc_validation_guards() -> None:
    with pytest.raises(ValueError):
        MlccSpec("C_bad", nominal_c_f=-1.0e-6, rated_v=10.0)
    with pytest.raises(ValueError):
        mlcc_dc_bias_factor(5.0, 10.0, dielectric="Z9Z")
