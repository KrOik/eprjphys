"""Tests for BGA escape routing channel capacity and layer-count estimator."""

from __future__ import annotations

import pytest

from eprjphys.solvers.bga_fanout_escape import BgaEscapeSpec, evaluate_bga_escape


def test_0p8mm_bga_dogbone_vs_0p4mm_requires_hdi() -> None:
    coarse = evaluate_bga_escape(BgaEscapeSpec(rows=16, cols=16, pitch_mm=0.80, pad_mm=0.40))
    assert coarse["total_balls"] == 256
    assert coarse["dogbone_feasible"] is True
    assert coarse["tracks_per_pad_channel"] >= 1
    assert coarse["min_signal_layers_standard"] >= 2

    fine = evaluate_bga_escape(
        BgaEscapeSpec(
            rows=16,
            cols=16,
            pitch_mm=0.40,
            pad_mm=0.25,
            dogbone_via_pad_mm=0.35,
            hdi_microvia_pad_mm=0.20,
            trace_width_mm=0.075,
            clearance_mm=0.075,
        )
    )
    assert fine["dogbone_feasible"] is False
    assert fine["hdi_vip_feasible"] is True
    assert fine["min_signal_layers_hdi"] <= fine["min_signal_layers_standard"]


def test_depop_and_ring_sum_conservation() -> None:
    res = evaluate_bga_escape(BgaEscapeSpec(rows=12, cols=12, depop_rows=4, depop_cols=4))
    assert res["total_balls"] == 144 - 16
    assert sum(r["ball_count"] for r in res["rings"]) == 144


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="pad_mm must be < pitch_mm"):
        BgaEscapeSpec(pitch_mm=0.5, pad_mm=0.5)
    with pytest.raises(ValueError, match="depop dimensions"):
        BgaEscapeSpec(rows=8, cols=8, depop_rows=8)
