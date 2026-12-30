"""Tests for krylov_thermal_rom Arnoldi MOR solver (Wave 166)."""

import pytest

from eprjphys.solvers.krylov_thermal_rom import (
    KrylovThermalRomSpec,
    solve_krylov_thermal_rom,
)


def test_krylov_rom_matches_fom_dc_and_transient() -> None:
    res = solve_krylov_thermal_rom(KrylovThermalRomSpec())
    assert res["confidence_level"] == "verified"
    assert res["dc_err_rel"] < 1e-10
    assert res["orth_err"] < 1e-12
    assert res["max_trans_err_pct"] < 1.0
    assert res["compression_ratio"] >= 20.0


def test_invalid_rom_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_krylov_thermal_rom(KrylovThermalRomSpec(rom_order=1))
