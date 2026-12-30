"""Unit tests for 3D BEM capacitance matrix extractor."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_3d_bem_cap_matrix import (
    Bem3DCapSpec,
    solve_em_3d_bem_cap_matrix,
)


def test_em_3d_bem_cap_symmetry_spd_and_fringing() -> None:
    res = solve_em_3d_bem_cap_matrix(Bem3DCapSpec())
    assert res["sym_err"] == 0.0
    assert res["pot_res"] < 1e-12
    assert res["c_sym_err"] < 1e-14
    assert res["spd_ok"] is True
    assert res["fringe_ratio"] > 1.0
    assert res["c_mutual_pf"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_em_3d_bem_cap_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_em_3d_bem_cap_matrix(Bem3DCapSpec(pad_size_mm=0.0))
    with pytest.raises(ValueError, match="sub_n"):
        solve_em_3d_bem_cap_matrix(Bem3DCapSpec(sub_n=1))
