"""Unit tests for coupled 2-conductor 1D Yee vector FDTD crosstalk solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_microstrip_coupled_crosstalk_fdtd import (
    CoupledFdtd1DSpec,
    solve_coupled_crosstalk_fdtd_1d,
)


def test_coupled_fdtd_1d_uncoupled_and_energy() -> None:
    unc = solve_coupled_crosstalk_fdtd_1d(CoupledFdtd1DSpec(l_mut_nh_m=0.0, c_mut_pf_m=0.0))
    assert unc["victim_peak_mv"] < 1e-11
    assert unc["max_energy_drift"] < 1e-12

    cpl = solve_coupled_crosstalk_fdtd_1d(CoupledFdtd1DSpec())
    assert cpl["victim_peak_mv"] > 10.0
    assert cpl["max_energy_drift"] < 1e-12
    assert cpl["provenance"]["conservation"]["passed"] is True


def test_coupled_fdtd_1d_invalid() -> None:
    with pytest.raises(ValueError, match="positive definite"):
        solve_coupled_crosstalk_fdtd_1d(CoupledFdtd1DSpec(l_mut_nh_m=500.0))
