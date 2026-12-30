"""Unit tests for 2D electrostatic FVM and Peck ECM dendrite migration screening."""

from __future__ import annotations

import pytest

from eprjphys.solvers.electrochemical_dendrite_migration_2d import (
    EcmMigrationSpec,
    solve_electrochemical_migration_2d,
)


def test_ecm_migration_charge_conservation_and_pp_limit() -> None:
    res = solve_electrochemical_migration_2d(EcmMigrationSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "screen_only"
    assert res["charge_err_rel"] < 1e-12
    assert res["pp_err_rel"] < 1e-12
    assert res["ecm_mttf_hours"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_ecm_migration_monotonicity() -> None:
    low_v = solve_electrochemical_migration_2d(EcmMigrationSpec(v_bias_v=12.0))
    high_v = solve_electrochemical_migration_2d(EcmMigrationSpec(v_bias_v=48.0))
    assert high_v["e_max_kv_mm"] > low_v["e_max_kv_mm"]
    assert high_v["ecm_mttf_hours"] < low_v["ecm_mttf_hours"]

    wide_gap = solve_electrochemical_migration_2d(EcmMigrationSpec(gap_mm=0.5))
    assert wide_gap["ecm_mttf_hours"] > low_v["ecm_mttf_hours"] or (
        wide_gap["e_max_kv_mm"] < low_v["e_max_kv_mm"]
    )
    # Compare wide gap against same bias (24 V):
    base = solve_electrochemical_migration_2d(EcmMigrationSpec(gap_mm=0.25, v_bias_v=24.0))
    wide_same_v = solve_electrochemical_migration_2d(EcmMigrationSpec(gap_mm=0.5, v_bias_v=24.0))
    assert wide_same_v["ecm_mttf_hours"] > base["ecm_mttf_hours"]


def test_ecm_migration_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_electrochemical_migration_2d(EcmMigrationSpec(gap_mm=0.0))
    with pytest.raises(ValueError, match="RH or mesh"):
        solve_electrochemical_migration_2d(EcmMigrationSpec(rh_pct=120.0))
