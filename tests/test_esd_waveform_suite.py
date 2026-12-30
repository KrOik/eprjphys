"""Tests for component-level ESD waveform suite (HBM / CDM / MM)."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.esd_waveform_suite import (
    compare_esd_models,
    simulate_esd_rlc_discharge,
)


def test_hbm_short_circuit_matches_analytical_overdamped_rlc() -> None:
    v0 = 2000.0
    r = 1500.0
    ind_h = 7.5e-6
    c = 100e-12
    res = simulate_esd_rlc_discharge(
        "hbm",
        v_charge_v=v0,
        dut_v_hold_v=0.0,
        dut_r_on_ohm=0.0,
        duration_ns=400.0,
        dt_ns=0.1,
    )
    assert res["confidence_level"] == "verified"
    assert res["energy_rel"] < 1e-6

    # Analytical overdamped series RLC: I(t) = (V0 / (L*(s1 - s2))) * (e^{s1 t} - e^{s2 t})
    alpha = r / (2.0 * ind_h)
    w0_sq = 1.0 / (ind_h * c)
    disc = math.sqrt(alpha * alpha - w0_sq)
    s1, s2 = -alpha + disc, -alpha - disc
    t_s = np.asarray(res["times_ns"]) * 1.0e-9
    i_ref = (v0 / (ind_h * (s1 - s2))) * (np.exp(s1 * t_s) - np.exp(s2 * t_s))
    i_num = np.asarray(res["current_a_series"])
    peak_err = abs(float(np.max(i_num)) - float(np.max(i_ref))) / float(np.max(i_ref))
    assert peak_err < 0.005, f"peak_err={peak_err:.4e}"


def test_compare_esd_models_energy_and_risetime_ordering() -> None:
    comp = compare_esd_models(hbm_v=2000.0, cdm_v=500.0, mm_v=200.0)
    assert comp["provenance"]["conservation"]["passed"] is True
    for name in ("hbm", "cdm", "mm"):
        assert comp["models"][name]["energy_rel"] < 1e-6
    assert comp["models"]["cdm"]["rise_time_ns"] < 2.0
    assert comp["models"]["cdm"]["rise_time_ns"] < comp["models"]["hbm"]["rise_time_ns"]

    lo = simulate_esd_rlc_discharge("hbm", v_charge_v=1000.0)
    hi = simulate_esd_rlc_discharge("hbm", v_charge_v=2000.0)
    assert math.isclose(hi["stored_energy_uj"], 4.0 * lo["stored_energy_uj"], rel_tol=1e-12)
    assert hi["dut_energy_uj"] > 2.0 * lo["dut_energy_uj"]
