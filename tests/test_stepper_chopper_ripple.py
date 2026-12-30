"""Tests for stepper_chopper_ripple solver (Wave 147)."""

import pytest

from eprjphys.solvers.stepper_chopper_ripple import (
    StepperChopperSpec,
    analyze_stepper_chopper_ripple,
)


def test_periodic_closure_and_decay_comparison() -> None:
    slow = analyze_stepper_chopper_ripple(StepperChopperSpec(decay_mode="slow"))
    fast = analyze_stepper_chopper_ripple(StepperChopperSpec(decay_mode="fast"))
    assert slow["periodicity_err_a"] < 1e-12
    assert fast["periodicity_err_a"] < 1e-12
    assert fast["i_ripple_pp_a"] > slow["i_ripple_pp_a"]
    assert slow["rl_confidence"] == "verified"
    assert slow["confidence_level"] == "screen_only"


def test_invalid_stepper_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_stepper_chopper_ripple(StepperChopperSpec(decay_mode="unknown"))
