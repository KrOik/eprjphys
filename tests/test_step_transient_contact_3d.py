"""Unit tests for real STEP contact-patch -> 3D transient/steady & Cauer pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.services.step_contact import run_step_transient_contact_from_file
from eprjphys.solvers.step_transient_contact_3d import (
    StepTransientContactSpec,
    solve_step_transient_contact_3d,
)


def test_step_transient_contact_real_fixture() -> None:
    step_file = Path("tests/fixtures/public/thermal_feet.step")
    if not step_file.exists():
        pytest.skip("thermal_feet.step fixture not found")
    res = run_step_transient_contact_from_file(step_file)
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["contact_source"] == "step_brep_extracted"
    assert res["step_face_count"] > 0
    assert res["contact_area_mm2"] > 0.0
    assert res["tim_flux_err_rel"] < 1e-12
    assert res["trans_energy_err_rel"] < 1e-11
    assert res["cauer_freq_err"] < 1e-12
    assert res["all_conservation_passed"] is True


def test_step_transient_contact_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_step_transient_contact_3d(StepTransientContactSpec(power_w=0.0))
