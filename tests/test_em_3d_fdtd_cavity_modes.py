"""Unit tests for 3D full-wave Yee FDTD PEC cavity TE_101 solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_3d_fdtd_cavity_modes import (
    Fdtd3DCavitySpec,
    solve_fdtd_3d_cavity_te101,
)


def test_fdtd_3d_cavity_te101_energy_and_freq() -> None:
    res = solve_fdtd_3d_cavity_te101(Fdtd3DCavitySpec())
    assert res["max_energy_drift"] < 1e-12
    assert res["f101_err_pct"] < 1.5
    assert res["provenance"]["conservation"]["passed"] is True


def test_fdtd_3d_cavity_invalid() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_fdtd_3d_cavity_te101(Fdtd3DCavitySpec(nx=2))
    with pytest.raises(ValueError, match="Positive"):
        solve_fdtd_3d_cavity_te101(Fdtd3DCavitySpec(a_mm=0.0))
