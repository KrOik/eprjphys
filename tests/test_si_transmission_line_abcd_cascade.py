"""Tests for multi-segment lossy transmission-line ABCD cascade."""

from __future__ import annotations

from eprjphys.solvers.si_transmission_line_abcd_cascade import (
    TlineAbcdCascadeSpec,
    solve_tline_abcd_cascade,
)


def test_tline_abcd_cascade_unimodular_passive_reciprocal() -> None:
    res = solve_tline_abcd_cascade(TlineAbcdCascadeSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["det_err"] < 1e-13
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["recip_err"] < 1e-14
    assert res["s21_db"] < 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_tline_abcd_cascade_lossless_matched_is_unity() -> None:
    res = solve_tline_abcd_cascade(
        TlineAbcdCascadeSpec(
            segment_z_ohms=(50.0, 50.0),
            segment_len_mm=(20.0, 30.0),
            alpha_db_m=0.0,
        )
    )
    assert abs(res["s21_db"]) < 1e-12
    assert abs(res["max_sv"] - 1.0) < 1e-13
