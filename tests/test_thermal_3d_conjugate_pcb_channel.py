"""Unit tests for non-symmetric PCB-airflow conjugate heat transfer (BiCGSTAB)."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_conjugate_pcb_channel import (
    ConjugateChannelSpec,
    solve_conjugate_pcb_channel_bicgstab,
)


def test_conjugate_channel_bicgstab_enthalpy_and_flow() -> None:
    low = solve_conjugate_pcb_channel_bicgstab(ConjugateChannelSpec(m_dot_kg_s=0.004))
    high = solve_conjugate_pcb_channel_bicgstab(ConjugateChannelSpec(m_dot_kg_s=0.016))
    assert low["enthalpy_err_rel"] < 1e-11 and high["enthalpy_err_rel"] < 1e-11
    assert low["bicgstab_res"] < 1e-11 and high["bicgstab_res"] < 1e-11
    assert high["t_pcb_max_c"] < low["t_pcb_max_c"]
    assert high["provenance"]["conservation"]["passed"] is True


def test_conjugate_channel_invalid() -> None:
    with pytest.raises(ValueError, match="n_seg"):
        solve_conjugate_pcb_channel_bicgstab(ConjugateChannelSpec(m_dot_kg_s=0.0))
