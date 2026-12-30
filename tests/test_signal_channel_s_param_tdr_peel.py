"""Unit tests for 2-section ABCD S11(f) step TDR impedance extraction."""

from __future__ import annotations

import pytest

from eprjphys.solvers.signal_channel_s_param_tdr_peel import (
    TdrCascadeSpec,
    solve_tdr_cascade_extraction,
)


def test_tdr_cascade_matched_and_extraction() -> None:
    matched = solve_tdr_cascade_extraction(TdrCascadeSpec(z1_ohm=50.0, z2_ohm=50.0))
    assert matched["max_s11"] < 1e-13
    assert matched["z1_err_rel"] < 1e-12

    res = solve_tdr_cascade_extraction(TdrCascadeSpec())
    assert res["passive"] is True
    assert res["z1_err_rel"] < 0.05
    assert res["provenance"]["conservation"]["passed"] is True


def test_tdr_cascade_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_tdr_cascade_extraction(TdrCascadeSpec(z1_ohm=0.0))
    with pytest.raises(ValueError, match="er_eff"):
        solve_tdr_cascade_extraction(TdrCascadeSpec(er_eff=0.5))
