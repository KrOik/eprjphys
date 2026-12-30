"""Tests for QFN exposed-pad thermal via array coupled to 3D spreading."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_thermal_via_3d_array import (
    ThermalViaArraySpec,
    analyze_thermal_via_array,
)


def test_via_array_conductance_and_fill_ordering() -> None:
    air = analyze_thermal_via_array(ThermalViaArraySpec(fill_type="air"))
    epoxy = analyze_thermal_via_array(ThermalViaArraySpec(fill_type="epoxy"))
    cu = analyze_thermal_via_array(ThermalViaArraySpec(fill_type="copper"))
    assert air["conduction_confidence"] == "verified"
    assert air["cond_id_rel"] < 1e-12
    assert cu["r_pcb_k_w"] < epoxy["r_pcb_k_w"] < air["r_pcb_k_w"]
    assert cu["t_pad_c"] < air["t_pad_c"]


def test_via_array_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_thermal_via_array(ThermalViaArraySpec(fill_type="bad"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        analyze_thermal_via_array(ThermalViaArraySpec(solder_void_pct=99.0))
