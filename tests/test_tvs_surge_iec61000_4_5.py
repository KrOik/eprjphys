"""Tests for IEC 61000-4-5 8/20 us surge TVS clamping & energy ledger."""

from __future__ import annotations

import pytest

from eprjphys.solvers.tvs_surge_iec61000_4_5 import TvsSurgeSpec, analyze_tvs_surge_8_20


def test_tvs_surge_energy_conservation_exact() -> None:
    res = analyze_tvs_surge_8_20(TvsSurgeSpec())
    assert res["energy_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["energy_balance_rel"] < 1e-12
    assert res["v_clamp_peak_v"] > 28.0
    assert res["p_tvs_peak_w"] > 0.0
    assert res["p_rating_8_20_w"] > 600.0


def test_tvs_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_tvs_surge_8_20(TvsSurgeSpec(v_oc_kv=0.0))
    with pytest.raises(ValueError):
        analyze_tvs_surge_8_20(TvsSurgeSpec(r_dyn_tvs_ohm=0.0))
