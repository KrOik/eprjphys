"""Tests for copper plane via-pad DC spreading resistance solver."""

from __future__ import annotations

from eprjphys.solvers.conductive_3d_fvm_aniso_via_pad_spreading import (
    ViaPadSpreadSpec,
    solve_via_pad_spreading_dc,
)


def test_via_pad_spreading_dc_kcl_and_thickness_scaling() -> None:
    res = solve_via_pad_spreading_dc(ViaPadSpreadSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_kcl_err"] < 1e-12
    assert res["scale_err"] < 1e-12
    assert res["r_2oz_mohm"] < res["r_1oz_mohm"]
    assert res["provenance"]["conservation"]["passed"] is True
