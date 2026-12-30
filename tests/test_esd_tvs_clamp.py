"""Tests for IEC 61000-4-2 ESD surge & TVS clamping network transient solver."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.esd_tvs_clamp import (
    EsdClampNetworkSpec,
    iec61000_4_2_current_a,
    simulate_esd_tvs_clamp,
)


def test_iec61000_4_2_peak_and_linearity() -> None:
    t = np.geomspace(1.0e-11, 1.5e-7, 1000)
    i8 = iec61000_4_2_current_a(t, v_charge_kv=8.0)
    i4 = iec61000_4_2_current_a(t, v_charge_kv=4.0)
    assert math.isclose(float(np.max(i8)), 30.0, rel_tol=1.0e-3)
    assert math.isclose(float(np.max(i4)), 15.0, rel_tol=1.0e-3)
    assert float(iec61000_4_2_current_a(0.0, v_charge_kv=8.0)) == 0.0


def test_series_resistance_protects_ic_and_tvs_absorbs_most_energy() -> None:
    unprotected = simulate_esd_tvs_clamp(
        EsdClampNetworkSpec(r_series_ohm=0.5, l_series_nh=0.5, tvs_l_stub_nh=3.0)
    )
    protected = simulate_esd_tvs_clamp(
        EsdClampNetworkSpec(r_series_ohm=22.0, l_series_nh=3.0, tvs_l_stub_nh=0.5)
    )
    assert unprotected["max_kcl_residual_a"] < 1.0e-9
    assert protected["max_kcl_residual_a"] < 1.0e-9
    assert protected["peak_i_ic_a"] < unprotected["peak_i_ic_a"]
    assert protected["peak_v_ic_v"] < unprotected["peak_v_ic_v"]
    assert protected["tvs_energy_share_pct"] > 90.0
    assert protected["passed"] is True
