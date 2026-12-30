"""Tests for 3D diffuse-gray rectangular enclosure radiosity solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_radiation_view_factor_enclosure import (
    EnclosureRadiositySpec,
    solve_enclosure_radiosity_3d,
)


def test_enclosure_radiosity_closure_reciprocity_and_energy() -> None:
    res = solve_enclosure_radiosity_3d(EnclosureRadiositySpec())
    assert res["closure_err"] < 1e-13
    assert res["recip_err"] < 1e-14
    assert res["net_rad_err"] < 1e-12
    assert res["q_faces_w"][0] > 0.0  # hot PCB bottom radiates net positive heat
    assert res["provenance"]["conservation"]["passed"] is True
