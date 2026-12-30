"""Unit tests for analytical conformal-mapping CPW/CBCPW elliptic solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_cpw_conformal_elliptic import (
    CpwConformalSpec,
    solve_cpw_conformal_elliptic,
)


def test_cpw_conformal_air_limit_duality_and_backing() -> None:
    air = solve_cpw_conformal_elliptic(CpwConformalSpec(er_sub=1.0, backed_ground=True))
    assert abs(air["eps_eff"] - 1.0) < 1e-14
    assert air["duality_err"] < 1e-13

    cpw = solve_cpw_conformal_elliptic(CpwConformalSpec(backed_ground=False))
    cbcpw = solve_cpw_conformal_elliptic(CpwConformalSpec(backed_ground=True))
    assert cpw["duality_err"] < 1e-13 and cbcpw["duality_err"] < 1e-13
    assert cbcpw["z0_ohm"] < cpw["z0_ohm"]
    assert cbcpw["provenance"]["conservation"]["passed"] is True


def test_cpw_conformal_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_cpw_conformal_elliptic(CpwConformalSpec(signal_w_mm=0.0))
    with pytest.raises(ValueError, match="er_sub"):
        solve_cpw_conformal_elliptic(CpwConformalSpec(er_sub=0.8))
