"""Unit tests for differential via stub-resonance S-parameter & backdrill solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.via_differential_stub_3d_sparam import (
    DiffViaStubSpec,
    analyze_diff_via_stub_backdrill,
)


def test_diff_via_stub_energy_and_backdrill_gain() -> None:
    res = analyze_diff_via_stub_backdrill(DiffViaStubSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["energy_err"] < 1e-13
    assert res["sdd21_min_after_db"] > res["sdd21_min_before_db"]
    assert res["f_notch_after_ghz"] > res["f_notch_before_ghz"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_diff_via_stub_zero_stub_transparent() -> None:
    res = analyze_diff_via_stub_backdrill(DiffViaStubSpec(stub_mm=0.0))
    assert res["sdd21_min_before_db"] == pytest.approx(0.0, abs=1e-14)
    assert res["sdd21_min_after_db"] == pytest.approx(0.0, abs=1e-14)


def test_diff_via_stub_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_diff_via_stub_backdrill(DiffViaStubSpec(stub_mm=-0.5))
