"""Tests for Dual-Dirac RJ/DJ BER 1e-12 jitter & IBIS slew-rate conversion."""

from __future__ import annotations

from eprjphys.solvers.ibis_tx_rx_jitter_eye_contour import (
    DualDiracJitterSpec,
    solve_ibis_jitter_eye_contour,
)


def test_dual_dirac_jitter_eye_and_ber_identity() -> None:
    res = solve_ibis_jitter_eye_contour(DualDiracJitterSpec())
    assert res["q_1e12_ber_err_rel"] < 1e-3
    assert 0.0 < res["eye_width_ui"] < 1.0
    assert res["provenance"]["conservation"]["passed"] is True
