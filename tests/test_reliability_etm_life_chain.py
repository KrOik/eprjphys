"""Unit tests for coupled Electro-Thermo-Mechanical (ETM) reliability life chain."""

from __future__ import annotations

import pytest

from eprjphys.solvers.reliability_etm_life_chain import (
    EtmReliabilitySpec,
    solve_reliability_etm_life_chain,
)


def test_etm_life_chain_zero_and_monotonicity() -> None:
    zero = solve_reliability_etm_life_chain(EtmReliabilitySpec(current_a=0.0))
    assert zero["t_op_c"] == 45.0
    assert zero["em_mttf_hours"] is None
    assert zero["all_submodels_passed"] is True

    low = solve_reliability_etm_life_chain(EtmReliabilitySpec(current_a=2.0))
    high = solve_reliability_etm_life_chain(EtmReliabilitySpec(current_a=5.0))
    assert high["t_op_c"] > low["t_op_c"]
    assert high["em_mttf_hours"] < low["em_mttf_hours"]
    assert high["solder_cycles_to_failure"] < low["solder_cycles_to_failure"]
    assert high["all_submodels_passed"] is True


def test_etm_life_chain_invalid() -> None:
    with pytest.raises(ValueError, match="Non-negative"):
        solve_reliability_etm_life_chain(EtmReliabilitySpec(current_a=-1.0))
