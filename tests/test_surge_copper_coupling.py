"""Tests for IEC 61000-4-5 surge clamp & copper-trace pulse coupling solver."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.surge_copper_coupling import (
    SurgeCopperSpec,
    simulate_surge_copper_coupling,
)


def test_short_circuit_8_20us_peak_and_timing() -> None:
    spec = SurgeCopperSpec(
        v_surge_v=1000.0,
        r_gen_ohm=2.0,
        waveform="8_20us",
        trace_width_mm=5.0,
        trace_thickness_mm=0.07,
        trace_length_mm=1.0,
        clamp_v_br_v=0.0,
        clamp_r_dyn_ohm=0.0,
        max_temp_c=300.0,
    )
    res = simulate_surge_copper_coupling(spec, duration_us=80.0, dt_us=0.05)
    assert math.isclose(res["peak_current_a"], 500.0, rel_tol=0.01)
    t_us = np.asarray(res["times_us"])
    i_a = np.asarray(res["current_a_series"])
    pk_idx = int(np.argmax(i_a))
    # IEC 61000-4-5 Heidler 8/20 us timing sanity
    t10 = float(t_us[np.searchsorted(i_a[:pk_idx], 0.1 * i_a[pk_idx])])
    t90 = float(t_us[np.searchsorted(i_a[:pk_idx], 0.9 * i_a[pk_idx])])
    t_front = 1.25 * (t90 - t10)
    t_half = float(t_us[pk_idx + int(np.argmin(np.abs(i_a[pk_idx:] - 0.5 * i_a[pk_idx])))])
    assert 6.0 <= t_front <= 9.6
    assert 16.0 <= t_half <= 24.0
    assert res["circuit_energy_rel"] < 1e-7
    assert res["thermal_energy_rel"] < 1e-7
    assert res["max_kcl_err_v"] < 1e-9


def test_surge_voltage_and_trace_width_scaling_and_segments() -> None:
    lo = simulate_surge_copper_coupling(
        SurgeCopperSpec(v_surge_v=500.0, r_gen_ohm=2.0, trace_width_mm=0.50)
    )
    hi = simulate_surge_copper_coupling(
        SurgeCopperSpec(v_surge_v=2000.0, r_gen_ohm=2.0, trace_width_mm=0.50)
    )
    wide = simulate_surge_copper_coupling(
        SurgeCopperSpec(v_surge_v=2000.0, r_gen_ohm=2.0, trace_width_mm=2.00)
    )
    assert hi["confidence_level"] == "screen_only"
    assert hi["provenance"]["conservation"]["passed"] is True
    assert hi["e_clamp_j"] > lo["e_clamp_j"]
    assert hi["i2t_a2s"] > lo["i2t_a2s"]
    assert hi["peak_temp_c"] > lo["peak_temp_c"]
    assert wide["peak_temp_c"] < hi["peak_temp_c"]
    assert wide["fusing_ratio"] < hi["fusing_ratio"]

    segs = hi["copper_pulse_piecewise_segments"]
    assert 1 <= len(segs) <= 40
    for seg in segs:
        assert seg["duration_ms"] > 0.0
        assert 0.0 <= seg["current_ratio"] <= 1.0
