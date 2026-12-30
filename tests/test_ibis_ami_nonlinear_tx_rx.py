"""Unit tests for nonlinear IBIS driver + causal channel + FFE/DFE EQ."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ibis_ami_nonlinear_tx_rx import (
    IbisAmiTxRxSpec,
    solve_ibis_ami_tx_rx,
)


def test_ibis_ami_kcl_dc_and_eq_opening() -> None:
    no_eq = solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(enable_eq=False))
    with_eq = solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(enable_eq=True))
    assert no_eq["driver_kcl_err_a"] < 1e-12
    assert no_eq["dc_loadline_err_v"] < 1e-9
    assert with_eq["driver_kcl_err_a"] < 1e-12
    assert with_eq["eye_height_mv"] > no_eq["eye_height_mv"]
    assert with_eq["provenance"]["conservation"]["passed"] is True


def test_ibis_ami_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(v_dd_v=0.0))
    with pytest.raises(ValueError, match="Invalid bit rate"):
        solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(n_ui=4))
