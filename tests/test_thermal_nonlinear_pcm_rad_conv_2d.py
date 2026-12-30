"""Unit tests for 2D transient PCM + T^4 radiation + convection FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_nonlinear_pcm_rad_conv_2d import (
    PcmRadConv2DSpec,
    solve_thermal_pcm_rad_conv_2d,
)


def test_pcm_rad_conv_2d_energy_ledger_and_rad_share() -> None:
    res = solve_thermal_pcm_rad_conv_2d(PcmRadConv2DSpec())
    assert res["energy_err_rel"] < 1e-10
    assert res["rad_share_pct"] > 5.0
    assert res["t_max_c"] > 65.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_pcm_rad_conv_2d_invalid() -> None:
    with pytest.raises(ValueError, match="emissivity"):
        solve_thermal_pcm_rad_conv_2d(PcmRadConv2DSpec(emissivity=1.5))
