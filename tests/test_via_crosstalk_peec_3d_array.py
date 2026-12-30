"""Unit tests for 3D vertical via-array PEEC mutual coupling & shielding."""

from __future__ import annotations

import pytest

from eprjphys.solvers.via_crosstalk_peec_3d_array import (
    ViaCrosstalkPeecSpec,
    solve_via_crosstalk_peec_array,
)


def test_via_crosstalk_symmetry_spd_and_shielding() -> None:
    bare = solve_via_crosstalk_peec_array(ViaCrosstalkPeecSpec(with_shield_vias=False))
    shield = solve_via_crosstalk_peec_array(ViaCrosstalkPeecSpec(with_shield_vias=True))
    assert bare["sym_err"] == 0.0 and bare["spd_ok"] is True
    assert shield["sym_err"] == 0.0 and shield["spd_ok"] is True
    assert shield["coupling_k"] < bare["coupling_k"]
    assert shield["provenance"]["conservation"]["passed"] is True


def test_via_crosstalk_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="pitch"):
        solve_via_crosstalk_peec_array(ViaCrosstalkPeecSpec(pitch_mm=0.2))
