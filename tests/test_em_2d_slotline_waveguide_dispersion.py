"""Tests for dielectric-filled rectangular waveguide TE_10 vp*vg dispersion."""

from __future__ import annotations

from eprjphys.solvers.em_2d_slotline_waveguide_dispersion import (
    DielectricWaveguideSpec,
    solve_waveguide_vp_vg_dispersion,
)


def test_waveguide_vp_vg_identity() -> None:
    res = solve_waveguide_vp_vg_dispersion(DielectricWaveguideSpec())
    assert res["max_identity_err"] < 1e-14
    assert res["sub_luminal"] is True
    assert res["provenance"]["conservation"]["passed"] is True
