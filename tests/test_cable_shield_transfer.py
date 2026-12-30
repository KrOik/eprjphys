"""Tests for cable-shield transfer impedance and pigtail EMI solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.cable_shield_transfer import (
    CableShieldSpec,
    solve_cable_shield_transfer,
)


def test_solid_copper_dc_limit_and_skin_attenuation() -> None:
    res = solve_cable_shield_transfer(
        CableShieldSpec(
            shield_type="solid_copper",
            outer_radius_mm=3.0,
            thickness_mm=0.12,
            freqs_hz=(1.0, 1.0e3, 1.0e6, 1.0e8, 1.0e9),
        )
    )
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["low_freq_vs_r0_rel"] < 1e-5
    # Solid copper diffusion drops sharply above skin depth (~0.066 mm @ 1 MHz).
    z_dc = res["sweep"][0]["z_t_mohm_m"]
    z_hf = res["sweep"][-1]["z_t_mohm_m"]
    assert z_hf < 1e-6 * z_dc


def test_braid_vs_foil_and_pigtail_penalty() -> None:
    braid95 = solve_cable_shield_transfer(CableShieldSpec(shield_type="braid_95pct"))
    braid85 = solve_cable_shield_transfer(CableShieldSpec(shield_type="braid_85pct"))
    foil = solve_cable_shield_transfer(CableShieldSpec(shield_type="foil_drain"))
    assert braid95["confidence_level"] == "screen_only"
    assert braid95["zt_100mhz_mohm_m"] < braid85["zt_100mhz_mohm_m"] < foil["zt_100mhz_mohm_m"]

    no_pig = solve_cable_shield_transfer(
        CableShieldSpec(shield_type="braid_95pct", pigtail_length_mm=0.0)
    )
    with_pig = solve_cable_shield_transfer(
        CableShieldSpec(shield_type="braid_95pct", pigtail_length_mm=25.0)
    )
    assert with_pig["max_pigtail_penalty_db"] > 20.0
    assert with_pig["sweep"][-1]["z_total_mohm"] > no_pig["sweep"][-1]["z_total_mohm"]


def test_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        solve_cable_shield_transfer(CableShieldSpec(outer_radius_mm=0.0))
    with pytest.raises(ValueError):
        solve_cable_shield_transfer(CableShieldSpec(shield_type="unknown"))  # type: ignore[arg-type]
