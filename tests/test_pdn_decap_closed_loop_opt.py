"""Unit tests for sensitivity-guided PDN decap optimizer."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pdn_decap_closed_loop_opt import (
    PdnDecapOptSpec,
    optimize_pdn_decaps,
)


def test_pdn_decap_opt_passivity_and_improvement() -> None:
    res = optimize_pdn_decaps(PdnDecapOptSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["passive"] is True
    assert res["inv_err"] < 1e-13
    assert res["added_caps"] > 0
    assert res["worst_after_mohm"] < res["worst_before_mohm"]
    assert res["reduction_pct"] > 10.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_pdn_decap_opt_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        optimize_pdn_decaps(PdnDecapOptSpec(z_target_ohm=0.0))
    with pytest.raises(ValueError):
        optimize_pdn_decaps(PdnDecapOptSpec(f_min_hz=1e7, f_max_hz=1e6))
