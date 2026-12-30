"""Tests for JEDEC JESD22-B111 PCB drop-shock modal Newmark-beta solver."""

from __future__ import annotations

from eprjphys.solvers.mechanics_pcb_drop_shock_modal import (
    DropShockModalSpec,
    solve_pcb_drop_shock_modal,
)


def test_pcb_drop_shock_modal_energy_exact() -> None:
    res = solve_pcb_drop_shock_modal(DropShockModalSpec())
    assert res["max_energy_err_rel"] < 1e-10
    assert res["max_deflection_mm"] > 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
