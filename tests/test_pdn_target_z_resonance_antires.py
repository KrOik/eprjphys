"""Tests for two-capacitor parallel PDN anti-resonance peak & passivity."""

from __future__ import annotations

from eprjphys.solvers.pdn_target_z_resonance_antires import (
    TwoCapAntiresSpec,
    solve_pdn_two_cap_antires,
)


def test_pdn_two_cap_antires_passive_and_accurate() -> None:
    res = solve_pdn_two_cap_antires(TwoCapAntiresSpec())
    assert res["passive"] is True
    assert res["rel_err"] < 0.02
    assert res["provenance"]["conservation"]["passed"] is True
