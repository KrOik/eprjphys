"""Unit tests for multi-conductor coupled lossy RLGC modal transient solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.mtl_lossy_modal_transient import (
    MtlModalTransientSpec,
    solve_mtl_lossy_modal_transient,
)


def test_mtl_modal_transient_uncoupled_zero_crosstalk() -> None:
    res = solve_mtl_lossy_modal_transient(
        MtlModalTransientSpec(l_mut_nh_m=0.0, c_mut_pf_m=0.0, r_dc_ohm_m=0.0, loss_tan=0.0)
    )
    assert res["fext_peak_mv"] < 1e-10
    assert res["passive"] is True
    assert res["max_rec_err"] < 1e-12
    assert abs(res["delay_peak_ps"] - res["delay_uncoupled_ref_ps"]) <= 6.0


def test_mtl_modal_transient_coupled_passive_and_reciprocal() -> None:
    res = solve_mtl_lossy_modal_transient(MtlModalTransientSpec())
    assert res["passive"] is True
    assert res["max_rec_err"] < 1e-12
    assert res["fext_peak_mv"] > 1.0
    assert res["thru_peak_v"] > 0.5
    assert res["provenance"]["conservation"]["passed"] is True


def test_mtl_modal_transient_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="n_conductors"):
        solve_mtl_lossy_modal_transient(MtlModalTransientSpec(n_conductors=1))
    with pytest.raises(ValueError, match="positive"):
        solve_mtl_lossy_modal_transient(MtlModalTransientSpec(length_mm=0.0))
    with pytest.raises(ValueError, match="positive definite"):
        solve_mtl_lossy_modal_transient(MtlModalTransientSpec(l_mut_nh_m=500.0))
