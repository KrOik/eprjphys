"""Tests for controlled-impedance fabrication Monte-Carlo yield & sensitivity analyzer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.impedance import edge_coupled_diff_impedance, microstrip_z0_ohm
from eprjphys.solvers.impedance_yield import ImpedanceFabSpec, evaluate_impedance_yield


def test_zero_tolerance_exact_nominal_collapse() -> None:
    z_exact, _ = microstrip_z0_ohm(0.20, 0.10, 0.035, 4.2)
    spec = ImpedanceFabSpec(
        topology="microstrip",
        target_ohm=z_exact,
        tolerance_pct=10.0,
        w_mm=0.20,
        h_mm=0.10,
        t_mm=0.035,
        er=4.2,
        w_tol_mm=0.0,
        h_tol_pct=0.0,
        t_tol_pct=0.0,
        er_tol_pct=0.0,
    )
    res = evaluate_impedance_yield(spec, n_samples=200, seed=7)
    assert math.isclose(res["z_nominal_ohm"], z_exact, abs_tol=1e-12)
    assert math.isclose(res["z_mean_ohm"], z_exact, abs_tol=1e-12)
    assert res["z_std_ohm"] == 0.0
    assert res["yield_pct"] == 100.0
    assert res["passed"] is True
    assert res["cpk"] is None


def test_diff_microstrip_seed_reproducible_and_variance_sums_to_100() -> None:
    _, _, z_diff_exact, _ = edge_coupled_diff_impedance(
        0.15, 0.15, 0.10, 0.035, 4.2, topology="microstrip"
    )
    spec = ImpedanceFabSpec(
        topology="diff_microstrip",
        target_ohm=z_diff_exact,
        tolerance_pct=10.0,
        w_mm=0.15,
        s_mm=0.15,
        h_mm=0.10,
        t_mm=0.035,
        er=4.2,
        w_tol_mm=0.015,
        s_tol_mm=0.015,
        h_tol_pct=10.0,
        t_tol_pct=10.0,
        er_tol_pct=4.0,
    )
    r1 = evaluate_impedance_yield(spec, n_samples=1200, seed=123)
    r2 = evaluate_impedance_yield(spec, n_samples=1200, seed=123)
    assert r1["z_mean_ohm"] == r2["z_mean_ohm"]
    assert r1["yield_pct"] == r2["yield_pct"]
    assert math.isclose(r1["z_nominal_ohm"], z_diff_exact, abs_tol=1e-12)
    assert r1["r2_fit"] > 0.95
    assert math.isclose(sum(r1["variance_contributions_pct"].values()), 100.0, abs_tol=1e-6)
    # Physical sign checks: wider trace lowers Z, thicker dielectric raises Z, higher Er lowers Z.
    assert r1["elasticities"]["w_mm"] < 0.0
    assert r1["elasticities"]["h_mm"] > 0.0
    assert r1["elasticities"]["er"] < 0.0
    assert r1["elasticities"]["s_mm"] > 0.0
    assert sum(b["count"] for b in r1["histogram"]) == 1200


def test_tighter_tolerance_improves_yield_and_cpk() -> None:
    _, _, z_nom, _ = edge_coupled_diff_impedance(
        0.16, 0.16, 0.12, 0.035, 4.2, topology="coated_microstrip"
    )
    loose = ImpedanceFabSpec(
        topology="diff_coated_microstrip",
        target_ohm=z_nom,
        tolerance_pct=5.0,
        w_mm=0.16,
        s_mm=0.16,
        h_mm=0.12,
        w_tol_mm=0.03,
        h_tol_pct=15.0,
    )
    tight = ImpedanceFabSpec(
        topology="diff_coated_microstrip",
        target_ohm=z_nom,
        tolerance_pct=5.0,
        w_mm=0.16,
        s_mm=0.16,
        h_mm=0.12,
        w_tol_mm=0.01,
        h_tol_pct=5.0,
    )
    rl = evaluate_impedance_yield(loose, n_samples=1500, seed=9)
    rt = evaluate_impedance_yield(tight, n_samples=1500, seed=9)
    assert rt["z_std_ohm"] < rl["z_std_ohm"]
    assert rt["yield_pct"] > rl["yield_pct"]
    assert rt["cpk"] > rl["cpk"]


def test_stripline_and_validation_guards() -> None:
    spec = ImpedanceFabSpec(topology="stripline", target_ohm=50.0, w_mm=0.12, h_mm=0.15)
    res = evaluate_impedance_yield(spec, n_samples=400, seed=1)
    assert res["confidence_level"] == "screen_only"
    assert 20.0 < res["z_nominal_ohm"] < 90.0
    with pytest.raises(ValueError, match="er must be >= 1.0"):
        ImpedanceFabSpec(topology="microstrip", target_ohm=50.0, er=0.8)
    with pytest.raises(ValueError, match="Unsupported impedance topology"):
        ImpedanceFabSpec(topology="coax", target_ohm=50.0)  # type: ignore[arg-type]
