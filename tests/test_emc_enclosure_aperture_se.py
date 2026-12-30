"""Tests for EMC enclosure slot/ventilation-array SE & cavity eigenmodes."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.emc_enclosure_aperture_se import (
    EnclosureSlotSpec,
    analyze_enclosure_aperture_se,
)


def test_cavity_eigenmode_exact_and_array_penalty() -> None:
    single = analyze_enclosure_aperture_se(EnclosureSlotSpec(n_apertures=1))
    assert single["cavity_confidence"] == "verified"
    f_expected = 0.5 * 299_792_458.0 * math.sqrt((1.0 / 0.2) ** 2 + (1.0 / 0.15) ** 2) * 1e-6
    assert single["f_cavity_min_mhz"] == pytest.approx(f_expected, rel=1e-12)
    assert single["provenance"]["conservation"]["passed"] is True

    arr = analyze_enclosure_aperture_se(EnclosureSlotSpec(n_apertures=16, aperture_pitch_mm=10.0))
    assert arr["se_1ghz_db"] < single["se_1ghz_db"]


def test_slot_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_enclosure_aperture_se(EnclosureSlotSpec(slot_length_mm=0.0))
    with pytest.raises(ValueError):
        analyze_enclosure_aperture_se(EnclosureSlotSpec(n_apertures=0))
