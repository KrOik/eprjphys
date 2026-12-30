"""Unit tests for 3D Q1 hexahedral transient thermal FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_q1_hex_transient import (
    Q1HexTransientSpec,
    solve_thermal_3d_q1_hex_transient,
)


def test_q1_hex_transient_energy_and_uniform_limit() -> None:
    uni = solve_thermal_3d_q1_hex_transient(Q1HexTransientSpec(uniform_check=True))
    assert uni["energy_err_rel"] < 1e-12
    assert uni["uni_err_rel"] is not None and uni["uni_err_rel"] < 1e-12
    assert uni["provenance"]["conservation"]["passed"] is True

    spot = solve_thermal_3d_q1_hex_transient(Q1HexTransientSpec(uniform_check=False))
    assert spot["energy_err_rel"] < 1e-12
    assert spot["dt_max_k"] > uni["dt_max_k"]


def test_q1_hex_transient_invalid() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_3d_q1_hex_transient(Q1HexTransientSpec(nx=1))
