"""Unit tests for 2D MQS conductor loss with Huray & Hammerstad roughness."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ac_skin_roughness_huray_2d import (
    HurayRoughnessSpec,
    solve_ac_skin_roughness_huray_2d,
)


def test_huray_smooth_surface_and_dc_limits() -> None:
    smooth = solve_ac_skin_roughness_huray_2d(
        HurayRoughnessSpec(snowball_radius_um=0.0, rms_roughness_um=0.0)
    )
    assert smooth["k_huray"] == 1.0
    assert smooth["k_hammerstad"] == 1.0
    assert smooth["power_err_rel"] < 1e-13

    dc = solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec(freq_ghz=0.0))
    assert dc["skin_depth_um"] is None
    assert dc["k_huray"] == 1.0 and dc["k_hammerstad"] == 1.0


def test_huray_frequency_monotonicity_and_invalid() -> None:
    low_f = solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec(freq_ghz=2.0))
    hi_f = solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec(freq_ghz=28.0))
    assert hi_f["k_huray"] > low_f["k_huray"] > 1.0
    assert hi_f["alpha_huray_db_m"] > low_f["alpha_huray_db_m"]
    assert hi_f["provenance"]["conservation"]["passed"] is True

    with pytest.raises(ValueError, match="freq_ghz"):
        solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec(freq_ghz=-1.0))
    with pytest.raises(ValueError, match="non-negative"):
        solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec(snowball_radius_um=-0.1))
