"""Unit tests for 3D thermal FVM Arnoldi/Krylov model order reduction."""

from __future__ import annotations

import pytest

from eprjphys.solvers.krylov_lanczos_thermal_3d_mor import (
    Krylov3DMorSpec,
    solve_krylov_thermal_3d_mor,
)


def test_krylov_thermal_3d_mor_accuracy_and_compression() -> None:
    res = solve_krylov_thermal_3d_mor(Krylov3DMorSpec())
    assert res["n_full"] == 400
    assert res["r_rom"] <= 12
    assert res["compression_ratio"] > 30.0
    assert res["orth_err"] < 1e-12
    assert res["dc_err_rel"] < 1e-11
    assert res["max_trans_err_rel"] < 0.05
    assert res["provenance"]["conservation"]["passed"] is True


def test_krylov_thermal_3d_mor_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_krylov_thermal_3d_mor(Krylov3DMorSpec(nx=2))
    with pytest.raises(ValueError, match="rom_order"):
        solve_krylov_thermal_3d_mor(Krylov3DMorSpec(rom_order=1))
