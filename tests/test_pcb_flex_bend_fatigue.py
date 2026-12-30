"""Tests for pcb_flex_bend_fatigue solver (Wave 149)."""

import pytest

from eprjphys.solvers.pcb_flex_bend_fatigue import (
    FlexBendSpec,
    analyze_pcb_flex_bend_fatigue,
)


def test_strain_geometry_and_ra_vs_ed_life() -> None:
    ra = analyze_pcb_flex_bend_fatigue(FlexBendSpec(foil_type="ra"))
    ed = analyze_pcb_flex_bend_fatigue(FlexBendSpec(foil_type="ed"))
    assert ra["geom_err_rel"] < 1e-12
    assert ra["fatigue_cycles_est"] > ed["fatigue_cycles_est"]
    assert ra["strain_confidence"] == "verified"
    assert ra["confidence_level"] == "screen_only"


def test_invalid_flex_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_pcb_flex_bend_fatigue(FlexBendSpec(foil_type="gold"))
