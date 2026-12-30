"""Tests for bga_solder_ir_em solver (Wave 146)."""

import pytest

from eprjphys.solvers.bga_solder_ir_em import BgaBallIrSpec, analyze_bga_solder_ir_em


def test_kcl_conservation_and_crowding_effect() -> None:
    res = analyze_bga_solder_ir_em(BgaBallIrSpec())
    assert res["kcl_err_a"] < 1e-12
    assert res["p_id_err_w"] < 1e-12
    assert res["i_hot_a"] > res["i_norm_a"]
    assert res["kcl_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"

    uni = analyze_bga_solder_ir_em(BgaBallIrSpec(crowd_factor=1.0))
    assert uni["mttf_hours"] > res["mttf_hours"]


def test_invalid_bga_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_bga_solder_ir_em(BgaBallIrSpec(n_crowded=20, n_balls=16))
