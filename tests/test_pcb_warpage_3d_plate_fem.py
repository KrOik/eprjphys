"""Unit tests for Classical Laminate Theory (CLT) ABD PCB thermal warpage solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_warpage_3d_plate_fem import (
    PcbWarpageCltSpec,
    PlyLayer,
    solve_pcb_warpage_clt,
)


def test_clt_asymmetric_warpage_and_spd() -> None:
    res = solve_pcb_warpage_clt(PcbWarpageCltSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["spd_ok"] is True
    assert res["sym_err"] < 1e-13
    assert res["res_rel"] < 1e-12
    assert res["bow_mm"] > 0.01
    assert res["provenance"]["conservation"]["passed"] is True


def test_clt_symmetric_zero_warpage_identity() -> None:
    sym = (
        PlyLayer(0.035, 110.0, 0.34, 17.0),
        PlyLayer(0.200, 22.0, 0.14, 14.0),
        PlyLayer(1.000, 22.0, 0.14, 14.0),
        PlyLayer(0.200, 22.0, 0.14, 14.0),
        PlyLayer(0.035, 110.0, 0.34, 17.0),
    )
    res = solve_pcb_warpage_clt(PcbWarpageCltSpec(plies=sym))
    assert res["b_coupling_rel"] < 1e-14
    assert res["bow_mm"] < 1e-12


def test_clt_timoshenko_bimaterial_exact() -> None:
    bi = (
        PlyLayer(0.100, 110.0, 0.0, 17.0),
        PlyLayer(0.900, 22.0, 0.0, 14.0),
    )
    res = solve_pcb_warpage_clt(PcbWarpageCltSpec(plies=bi))
    assert res["timoshenko_err_rel"] is not None and res["timoshenko_err_rel"] < 1e-12


def test_clt_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_pcb_warpage_clt(PcbWarpageCltSpec(plies=()))
