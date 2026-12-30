"""Unit tests for gray-diffuse 3-zone enclosure radiosity solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_radiation_view_factor import (
    EnclosureRadSpec,
    solve_enclosure_radiosity,
)


def test_enclosure_radiosity_conservation_and_reciprocity() -> None:
    res = solve_enclosure_radiosity(EnclosureRadSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert 0.0 < res["f12_view_factor"] < 1.0
    assert res["q_pcb_rad_w"] > 0.0
    assert res["row_err"] < 1e-12
    assert res["recip_err"] < 1e-12
    assert res["energy_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_enclosure_radiosity_infinite_parallel_plate_limit() -> None:
    # Very large plates relative to gap -> F12 -> 1 and Q_pcb -> Q_parallel_ref.
    res = solve_enclosure_radiosity(
        EnclosureRadSpec(plate_x_mm=10000.0, plate_y_mm=10000.0, gap_z_mm=1.0)
    )
    assert res["f12_view_factor"] > 0.999
    rel_diff = abs(res["q_pcb_rad_w"] - res["q_parallel_ref_w"]) / res["q_parallel_ref_w"]
    assert rel_diff < 1e-3


def test_enclosure_radiosity_isothermal_zero_flux() -> None:
    res = solve_enclosure_radiosity(
        EnclosureRadSpec(t_pcb_c=50.0, t_lid_c=50.0, t_wall_c=50.0)
    )
    assert abs(res["q_pcb_rad_w"]) < 1e-12
    assert abs(res["q_lid_rad_w"]) < 1e-12
    assert abs(res["q_wall_rad_w"]) < 1e-12


def test_enclosure_radiosity_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_enclosure_radiosity(EnclosureRadSpec(gap_z_mm=0.0))
    with pytest.raises(ValueError):
        solve_enclosure_radiosity(EnclosureRadSpec(eps_pcb=1.2))
