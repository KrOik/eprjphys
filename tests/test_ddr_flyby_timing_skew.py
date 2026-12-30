"""Tests for DDR4/DDR5 fly-by topology distributed loading, skew & VTT power."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ddr_flyby_timing_skew import DdrFlybySpec, analyze_ddr_flyby_timing


def test_ddr_flyby_invariant_and_loading_drops_z0() -> None:
    unloaded = analyze_ddr_flyby_timing(DdrFlybySpec(c_pin_pf=0.0))
    loaded = analyze_ddr_flyby_timing(DdrFlybySpec(c_pin_pf=1.5))
    assert loaded["tline_confidence"] == "verified"
    assert loaded["invariant_err"] < 1e-12
    assert unloaded["z_eff_ohm"] == pytest.approx(45.0, rel=1e-12)
    assert loaded["z_eff_ohm"] < unloaded["z_eff_ohm"]
    assert loaded["flyby_skew_ps"] > unloaded["flyby_skew_ps"]


def test_ddr_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_ddr_flyby_timing(DdrFlybySpec(n_chips=1))
    with pytest.raises(ValueError):
        analyze_ddr_flyby_timing(DdrFlybySpec(er_eff=0.5))
