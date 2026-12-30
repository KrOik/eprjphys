"""Unit tests for 3D Biot-Savart near-field magnetic scan plane solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.emi_nearfield_huygens_scan_3d import (
    NearFieldScan3DSpec,
    solve_nearfield_scan_3d,
)


def test_nearfield_scan_center_biot_savart_exact() -> None:
    res = solve_nearfield_scan_3d(NearFieldScan3DSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["center_err_rel"] < 1e-12
    assert res["h_peak_a_m"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_nearfield_scan_image_current_attenuation() -> None:
    no_img = solve_nearfield_scan_3d(NearFieldScan3DSpec(use_ground_image=False))
    far_gnd = solve_nearfield_scan_3d(NearFieldScan3DSpec(h_gnd_mm=1.0, use_ground_image=True))
    near_gnd = solve_nearfield_scan_3d(NearFieldScan3DSpec(h_gnd_mm=0.2, use_ground_image=True))
    assert near_gnd["h_peak_a_m"] < far_gnd["h_peak_a_m"] < no_img["h_peak_a_m"]


def test_nearfield_scan_zero_current_and_invalid() -> None:
    zero = solve_nearfield_scan_3d(NearFieldScan3DSpec(current_a=0.0))
    assert zero["h_peak_a_m"] == 0.0
    with pytest.raises(ValueError, match="positive"):
        solve_nearfield_scan_3d(NearFieldScan3DSpec(z_scan_mm=0.0))
    with pytest.raises(ValueError, match="positive"):
        solve_nearfield_scan_3d(NearFieldScan3DSpec(h_gnd_mm=-0.1))
