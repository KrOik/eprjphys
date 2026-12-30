"""Integration tests for automated public PCB & STEP fixture regression harness."""

from __future__ import annotations

from eprjphys.services.board_regression_harness import (
    run_public_fixture_regression_harness,
)


def test_public_fixture_regression_harness_all_pass() -> None:
    rep = run_public_fixture_regression_harness("tests/fixtures/public")
    assert rep["total"] >= 5
    assert rep["all_passed"] is True
    assert "PASS" in rep["markdown"]
    assert any(e["file"] == "thermal_feet.step" for e in rep["entries"])
    assert any(e["file"] == "mini_4layer.eprj3" for e in rep["entries"])
    assert any(e["file"] == "daplink_sanitized.epro2" for e in rep["entries"])
