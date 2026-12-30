"""Unit tests for unified SI/PDN/Via/TIM multi-physics signoff bundle."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.solvers.board_si_pdn_thermal_signoff_bundle import (
    SignoffBundleSpec,
    run_board_signoff_bundle,
    run_signoff_bundle,
)


def test_signoff_bundle_all_conservation_passed() -> None:
    res = run_signoff_bundle(SignoffBundleSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["all_conservation_passed"] is True
    assert res["si_duality_err"] < 1e-12
    assert res["tim_flux_err_rel"] < 1e-12
    assert res["pdn_f1_mhz"] > 0.0
    assert res["via_delta_r_elec_pct"] > 0.0


def test_signoff_bundle_real_board_fixture() -> None:
    from eprjphys.adapters import load_board

    fixture = Path("tests/fixtures/public/mini_4layer.eprj3")
    if not fixture.exists():
        pytest.skip("mini_4layer.eprj3 fixture not found")
    res = run_board_signoff_bundle(load_board(fixture))
    assert res["all_conservation_passed"] is True
    assert res["board_thickness_mm"] > 0.0


def test_signoff_bundle_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        run_signoff_bundle(SignoffBundleSpec(trace_width_mm=0.0))
