"""Tests for 3-phase MOSFET turn-on Miller plateau & charge ledger."""

from __future__ import annotations

from eprjphys.solvers.power_mosfet_gate_miller_switch import (
    MosfetMillerSwitchSpec,
    solve_mosfet_miller_turn_on,
)


def test_mosfet_miller_charge_and_energy_ledgers() -> None:
    res = solve_mosfet_miller_turn_on(MosfetMillerSwitchSpec())
    assert res["q_ledger_err"] < 1e-14
    assert res["energy_err_rel"] < 1e-14
    assert res["t_fv_ns"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
