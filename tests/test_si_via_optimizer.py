"""Independent benchmarks for high-speed via backdrill, stub resonance, and antipad optimizer."""

from __future__ import annotations

from eprjphys.solvers.si_via_ladder import ViaSpec
from eprjphys.solvers.si_via_optimizer import optimize_via_backdrill_and_antipad


def test_long_stub_triggers_backdrill_and_improves_s21():
    spec = ViaSpec(
        drill_mm=0.25,
        pad_mm=0.50,
        antipad_mm=0.80,
        spans_mm=(0.4, 1.4),
        stub_mm=1.4,
        er=4.2,
        returns_mm=(0.6, 0.6),
    )
    res = optimize_via_backdrill_and_antipad(
        spec,
        bit_rate_gbps=40.0,
        fab_tolerance_mm=0.20,
        resonance_margin=1.5,
        max_il_drop_db=0.5,
    )
    assert res["needs_backdrill"] is True
    assert res["max_residual_stub_mm"] < 1.4
    assert res["backdrilled_s21_nyq_db"] > res["baseline_s21_nyq_db"]
    assert res["max_passivity_sv"] <= 1.0 + 1e-10
    assert res["provenance"]["conservation"]["passed"] is True


def test_short_stub_no_backdrill_and_antipad_sweep():
    spec = ViaSpec(
        drill_mm=0.25,
        pad_mm=0.50,
        antipad_mm=0.65,
        spans_mm=(0.8,),
        stub_mm=0.2,
        er=4.2,
        returns_mm=(0.6, 0.6),
    )
    res = optimize_via_backdrill_and_antipad(
        spec,
        bit_rate_gbps=1.0,
        fab_tolerance_mm=0.15,
        resonance_margin=1.5,
    )
    assert res["needs_backdrill"] is False
    assert res["max_passivity_sv"] <= 1.0 + 1e-10
    assert len(res["antipad_curve"]) >= 2
    assert res["recommended_antipad_mm"] >= 0.65
