"""Unit tests for 3D transient coupled electro-thermal CN-Picard FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.electrothermal_transient_picard_3d import (
    TransientEt3DFvmSpec,
    solve_electrothermal_transient_3d,
)


def test_transient_et_3d_energy_and_feedback() -> None:
    res = solve_electrothermal_transient_3d(TransientEt3DFvmSpec())
    assert res["energy_err_rel"] < 1e-11
    assert res["t_max_c"] > 25.0
    assert res["p_final_w"] > res["p_init_w"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_transient_et_3d_zero_current_and_invalid() -> None:
    zero = solve_electrothermal_transient_3d(TransientEt3DFvmSpec(current_a=0.0))
    assert abs(zero["t_max_c"] - 25.0) < 1e-10
    assert zero["energy_err_rel"] < 1e-10 or zero["e_in_j"] == 0.0
    with pytest.raises(ValueError, match="Grid"):
        solve_electrothermal_transient_3d(TransientEt3DFvmSpec(nx=1))
    with pytest.raises(ValueError, match="Non-negative"):
        solve_electrothermal_transient_3d(TransientEt3DFvmSpec(current_a=-1.0))
