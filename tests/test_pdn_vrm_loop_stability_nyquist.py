"""Tests for VRM closed-loop + PDN decap bank Middlebrook stability audit."""

from __future__ import annotations

from eprjphys.solvers.pdn_vrm_loop_stability_nyquist import (
    VrmPdnStabilitySpec,
    solve_vrm_pdn_stability,
)


def test_vrm_pdn_stability_passive_and_nyquist_margin() -> None:
    res = solve_vrm_pdn_stability(VrmPdnStabilitySpec())
    assert res["passive_decap"] is True
    assert res["min_re_z_decap"] >= -1e-15
    assert res["nyquist_dist"] > 0.1
    assert res["z_peak_mohm"] > 0.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
