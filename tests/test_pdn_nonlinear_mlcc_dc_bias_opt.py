"""Unit tests for Class-II MLCC DC-bias derating & PDN sizing."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pdn_nonlinear_mlcc_dc_bias_opt import (
    MlccDcBiasPdnSpec,
    solve_pdn_mlcc_dc_bias,
)


def test_mlcc_dc_bias_nominal_limit_and_monotonic_derating() -> None:
    zero = solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec(v_dc_v=0.0))
    assert zero["c_eff_uf"] == 10.0
    assert zero["derate_pct"] == 0.0
    assert zero["passive"] is True

    mid = solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec(v_dc_v=3.3))
    high = solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec(v_dc_v=5.0))
    assert high["c_eff_uf"] < mid["c_eff_uf"] < zero["c_eff_uf"]
    assert mid["passive"] is True and high["passive"] is True
    assert mid["n_caps_needed"] >= 4
    assert mid["provenance"]["conservation"]["passed"] is True


def test_mlcc_dc_bias_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="v_dc >= 0"):
        solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec(v_dc_v=-1.0))
    with pytest.raises(ValueError, match="n_caps"):
        solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec(n_caps_nominal=0))
