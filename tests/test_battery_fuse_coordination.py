"""Tests for battery fuse-vs-trace I^2t coordination & selectivity solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.battery_fuse_coordination import (
    FuseCoordSpec,
    analyze_fuse_trace_coordination,
)


def test_fuse_protection_and_selectivity() -> None:
    safe = analyze_fuse_trace_coordination(
        FuseCoordSpec(trace_width_mm=3.0, copper_oz=2.0, upstream_i2t_melt_a2s=200.0)
    )
    assert safe["adiabatic_confidence"] == "verified"
    assert safe["status"] == "safe"
    assert safe["selectivity_ok"] is True

    thin = analyze_fuse_trace_coordination(FuseCoordSpec(trace_width_mm=0.3, copper_oz=0.5))
    assert thin["status"] == "trace_fuses_first"


def test_fuse_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_fuse_trace_coordination(
            FuseCoordSpec(fuse_i2t_melt_a2s=100.0, fuse_i2t_clear_a2s=50.0)
        )
