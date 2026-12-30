"""Tests for multilayer electromagnetic shielding effectiveness solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.magnetic_shielding_2d import (
    EmShieldSpec,
    ShieldLayer,
    analyze_em_shielding,
)


def test_zero_thickness_limit_and_schelkunoff_identity() -> None:
    import math

    # Exact thin-sheet limit at t = 1e-9 mm (1 pm) matches 20*log10(1 + eta0*sigma*t/2) < 1e-6 err
    tiny = analyze_em_shielding(
        EmShieldSpec(layers=(ShieldLayer("copper", 1.0e-9),), field_type="plane_wave")
    )
    se_thin_ref = 20.0 * math.log10(1.0 + 0.5 * 376.730313668 * 5.8e7 * 1.0e-12)
    assert math.isclose(tiny["sweep"][0]["se_total_db"], se_thin_ref, rel_tol=1e-4)

    ultra_thin = analyze_em_shielding(
        EmShieldSpec(layers=(ShieldLayer("copper", 1.0e-15),), field_type="plane_wave")
    )
    assert ultra_thin["se_max_db"] < 1.0e-6

    cu = analyze_em_shielding(
        EmShieldSpec(
            layers=(ShieldLayer("copper", 0.1),),
            field_type="near_magnetic",
            distance_mm=10.0,
            freqs_hz=(1.0e3, 1.0e5, 1.0e6, 1.0e7, 1.0e8),
        )
    )
    assert cu["confidence_level"] == "verified"
    assert cu["max_schelkunoff_err_db"] < 1.0e-10
    for row in cu["sweep"]:
        assert abs(
            row["se_total_db"]
            - (row["absorption_db"] + row["reflection_db"] + row["multiple_reflection_db"])
        ) < 1.0e-10


def test_magnetic_shielding_material_and_composite_advantage() -> None:
    freqs = (1.0e3, 1.0e8)
    cu = analyze_em_shielding(
        EmShieldSpec(layers=(ShieldLayer("copper", 0.2),), freqs_hz=freqs)
    )
    mu = analyze_em_shielding(
        EmShieldSpec(layers=(ShieldLayer("mu_metal", 0.2),), freqs_hz=freqs)
    )
    comp = analyze_em_shielding(
        EmShieldSpec(
            layers=(ShieldLayer("mu_metal", 0.2), ShieldLayer("copper", 0.2)), freqs_hz=freqs
        )
    )
    # Low-frequency near magnetic: mu-metal beats copper decisively.
    assert mu["sweep"][0]["se_total_db"] > cu["sweep"][0]["se_total_db"]
    # Composite beats either single layer at both 1 kHz and 100 MHz.
    assert comp["sweep"][0]["se_total_db"] > mu["sweep"][0]["se_total_db"]
    assert comp["sweep"][1]["se_total_db"] > cu["sweep"][1]["se_total_db"]

    with pytest.raises(ValueError):
        analyze_em_shielding(EmShieldSpec(layers=()))
