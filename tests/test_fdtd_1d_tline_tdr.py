"""Tests for fdtd_1d_tline_tdr solver (Wave 161)."""

import pytest

from eprjphys.solvers.fdtd_1d_tline_tdr import FdtdTdrSpec, solve_fdtd_1d_tline_tdr


def test_uniform_matched_line_zero_reflection() -> None:
    res = solve_fdtd_1d_tline_tdr(FdtdTdrSpec(z_disc_ohm=50.0, load_type="matched"))
    assert res["confidence_level"] == "verified"
    assert abs(res["gamma_min"]) < 1e-12 and abs(res["gamma_max"]) < 1e-12


def test_open_short_and_capacitive_dip() -> None:
    op = solve_fdtd_1d_tline_tdr(FdtdTdrSpec(z_disc_ohm=50.0, load_type="open"))
    sh = solve_fdtd_1d_tline_tdr(FdtdTdrSpec(z_disc_ohm=50.0, load_type="short"))
    dip = solve_fdtd_1d_tline_tdr(FdtdTdrSpec(z_disc_ohm=35.0, load_type="matched"))
    assert op["gamma_end"] > 0.9
    assert sh["gamma_end"] < -0.9
    assert dip["z_dip_ohm"] < 42.0


def test_invalid_fdtd_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_fdtd_1d_tline_tdr(FdtdTdrSpec(load_type="bad"))  # type: ignore[arg-type]
