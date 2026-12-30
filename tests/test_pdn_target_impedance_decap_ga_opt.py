"""Tests for discrete BOM PDN decoupling capacitor optimizer."""

from __future__ import annotations

from eprjphys.solvers.pdn_target_impedance_decap_ga_opt import (
    PdnDecapOptSpec,
    solve_pdn_decap_target_opt,
)


def test_pdn_decap_target_opt_passive_and_reduces_z() -> None:
    res = solve_pdn_decap_target_opt(PdnDecapOptSpec())
    assert res["passive"] is True
    assert res["z_final_mohm"] < res["z_init_mohm"]
    assert res["total_caps"] > 0
    assert res["provenance"]["conservation"]["passed"] is True
