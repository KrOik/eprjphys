"""Tests for 3D Q1 hexahedral FEM coupled electro-thermal solver."""

from __future__ import annotations

from eprjphys.solvers.conductive_3d_q1_hex_electrothermal import (
    Q1HexEt3DSpec,
    solve_conductive_3d_q1_hex_et,
)


def test_q1_hex_et_patch_and_coupled_conservation() -> None:
    patch = solve_conductive_3d_q1_hex_et(Q1HexEt3DSpec(mode="patch_test"))
    assert patch["patch_err"] < 1e-12

    res = solve_conductive_3d_q1_hex_et(Q1HexEt3DSpec(mode="coupled"))
    assert res["converged"] is True
    assert res["kcl_err_rel"] < 1e-12
    assert res["energy_err_rel"] < 1e-12
    assert res["t_max_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True
