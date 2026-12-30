"""Unit tests for multi-drop stub-loaded ABCD cascade with IBIS launch."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ibis_multidrop_ddr_topology_sim import (
    MultidropDdrSpec,
    solve_ibis_multidrop_ddr,
)


def test_multidrop_ddr_kcl_passivity_and_stub_penalty() -> None:
    short = solve_ibis_multidrop_ddr(MultidropDdrSpec(stub_len_mm=0.0))
    long = solve_ibis_multidrop_ddr(MultidropDdrSpec(stub_len_mm=10.0))
    assert short["passive"] is True and long["passive"] is True
    assert long["driver_kcl_err_a"] < 1e-12
    assert long["min_s21_db"] < short["min_s21_db"]
    assert long["provenance"]["conservation"]["passed"] is True


def test_multidrop_ddr_invalid() -> None:
    with pytest.raises(ValueError, match="n_drops"):
        solve_ibis_multidrop_ddr(MultidropDdrSpec(n_drops=0))
