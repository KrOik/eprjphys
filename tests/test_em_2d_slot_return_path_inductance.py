"""Unit tests for split-plane return-path slot discontinuity inductance."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_slot_return_path_inductance import (
    SlotReturnPathSpec,
    solve_slot_return_path_inductance,
)


def test_slot_return_path_continuous_limit_and_penalty() -> None:
    cont = solve_slot_return_path_inductance(SlotReturnPathSpec(slot_len_mm=0.0))
    assert cont["dl_slot_nh"] == 0.0
    assert cont["inductance_ratio"] == 1.0

    split = solve_slot_return_path_inductance(SlotReturnPathSpec(slot_len_mm=15.0))
    assert split["dl_slot_nh"] > 0.0
    assert split["v_cm_slot_mv"] > split["v_cm_cont_mv"]
    assert split["add_err"] < 1e-15


def test_slot_return_path_invalid() -> None:
    with pytest.raises(ValueError, match="slot_len"):
        solve_slot_return_path_inductance(SlotReturnPathSpec(slot_len_mm=-1.0))
