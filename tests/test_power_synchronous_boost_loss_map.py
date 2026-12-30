"""Tests for CCM synchronous boost converter gain & power ledger."""

from __future__ import annotations

from eprjphys.solvers.power_synchronous_boost_loss_map import (
    SyncBoostSpec,
    solve_sync_boost_ledger,
)


def test_sync_boost_volt_second_and_ledger() -> None:
    res = solve_sync_boost_ledger(SyncBoostSpec())
    assert res["vs_err_rel"] < 1e-14
    assert res["ledger_err_rel"] < 1e-14
    assert res["v_out_v"] < res["v_out_ideal_v"]
    assert res["provenance"]["conservation"]["passed"] is True
