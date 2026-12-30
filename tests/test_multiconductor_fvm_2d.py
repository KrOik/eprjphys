"""Tests for multiconductor_fvm_2d sparse FVM solver (Wave 151)."""

import pytest

from eprjphys.solvers.multiconductor_fvm_2d import (
    MultiCond2DSpec,
    solve_multiconductor_fvm_2d,
)


def test_stripline_3cond_symmetry_spd_and_duality() -> None:
    res = solve_multiconductor_fvm_2d(
        MultiCond2DSpec(n_conductors=3, topology="stripline", refinement=2, check_convergence=True)
    )
    assert res["confidence_level"] == "verified"
    assert res["sym_err"] < 1e-11
    assert res["spd_ok"] is True
    assert res["duality_err"] < 1e-11
    assert 0.0 < res["next_coeff"] < 0.5
    assert res["convergence"] is not None


def test_2cond_modes_and_microstrip_vacuum_duality() -> None:
    res = solve_multiconductor_fvm_2d(
        MultiCond2DSpec(n_conductors=2, topology="microstrip", refinement=2)
    )
    assert res["sym_err"] < 1e-11
    assert res["spd_ok"] is True
    assert res["duality_err"] < 1e-11
    assert res["z_even_ohm"] > res["z_odd_ohm"]


def test_invalid_multicond_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_multiconductor_fvm_2d(MultiCond2DSpec(n_conductors=1))
