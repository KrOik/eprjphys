"""Tests for DCM flyback converter volt-second balance & energy ledger."""

from __future__ import annotations

from eprjphys.solvers.power_flyback_dcm_ccm_loss import (
    FlybackDcmSpec,
    solve_flyback_dcm_ledger,
)


def test_flyback_dcm_volt_second_and_ledger() -> None:
    res = solve_flyback_dcm_ledger(FlybackDcmSpec())
    assert res["dcm_ok"] is True
    assert res["vs_err_rel"] < 1e-14
    assert res["ledger_err_rel"] < 1e-13
    assert 70.0 < res["efficiency_pct"] < 100.0
    assert res["provenance"]["conservation"]["passed"] is True
