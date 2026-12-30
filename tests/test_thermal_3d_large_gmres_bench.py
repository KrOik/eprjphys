"""Unit tests for large-scale 3D anisotropic PCB thermal FVM solver benchmark."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_large_gmres_bench import (
    Large3DBenchSpec,
    solve_thermal_3d_large_bench,
)


def test_thermal_3d_large_bench_default_24x24x8() -> None:
    res = solve_thermal_3d_large_bench(Large3DBenchSpec())
    assert res["n_cells"] == 4608
    assert abs(res["contrast_ratio"] - 1000.0) < 1e-9
    assert res["pcg_res"] < 1e-9
    assert res["gmres_res"] < 1e-9
    assert res["pcg_gmres_diff"] < 1e-8
    assert res["energy_err_rel"] < 1e-9
    assert res["t_max_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_thermal_3d_large_bench_splu_cross_check_and_zero_power() -> None:
    res = solve_thermal_3d_large_bench(Large3DBenchSpec(nx=8, ny=8, nz=4, include_splu=True))
    assert res["splu_diff"] is not None and res["splu_diff"] < 1e-8
    assert res["energy_err_rel"] < 1e-9

    zero = solve_thermal_3d_large_bench(Large3DBenchSpec(nx=6, ny=6, nz=3, power_w=0.0))
    assert zero["t_max_c"] == 25.0
    assert zero["energy_err_rel"] == 0.0


def test_thermal_3d_large_bench_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_3d_large_bench(Large3DBenchSpec(nx=2))
    with pytest.raises(ValueError, match="power_w"):
        solve_thermal_3d_large_bench(Large3DBenchSpec(power_w=-1.0))
