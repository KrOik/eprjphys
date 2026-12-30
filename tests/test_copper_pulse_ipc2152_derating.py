"""Tests for IPC-2152 copper ampacity scaling & exact inversion."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_ipc2152_derating import (
    Ipc2152AmpacitySpec,
    solve_ipc2152_ampacity,
)


def test_ipc2152_ampacity_inversion_and_ratio() -> None:
    res = solve_ipc2152_ampacity(Ipc2152AmpacitySpec())
    assert res["inv_err_rel"] < 1e-13
    assert res["layer_ratio_err"] < 1e-14
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
