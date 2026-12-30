"""Unit tests for 3D Q1 hexahedral anisotropic steady thermal FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_q1_hex_fem import (
    Thermal3DQ1HexSpec,
    solve_thermal_3d_q1_hex_fem,
)


def test_thermal_3d_q1_hex_patch_and_slab() -> None:
    pt = solve_thermal_3d_q1_hex_fem(Thermal3DQ1HexSpec(mode="patch_test"))
    assert pt["patch_err_k"] is not None and pt["patch_err_k"] < 1e-12
    assert pt["flux_err_rel"] < 1e-12
    assert pt["provenance"]["conservation"]["passed"] is True

    sl = solve_thermal_3d_q1_hex_fem(Thermal3DQ1HexSpec(mode="slab_1d"))
    assert sl["slab_err_rel"] is not None and sl["slab_err_rel"] < 1e-12
    assert sl["flux_err_rel"] < 1e-12
    assert sl["provenance"]["conservation"]["passed"] is True


def test_thermal_3d_q1_hex_invalid() -> None:
    with pytest.raises(ValueError, match=">= 2"):
        solve_thermal_3d_q1_hex_fem(Thermal3DQ1HexSpec(nx=1))
    with pytest.raises(ValueError, match="Unsupported mode"):
        solve_thermal_3d_q1_hex_fem(Thermal3DQ1HexSpec(mode="bad"))
