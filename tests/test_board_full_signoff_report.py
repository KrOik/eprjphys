"""Integration tests for comprehensive real-board multi-physics signoff report."""

from __future__ import annotations

import json

from eprjphys.services.board_full_signoff_report import (
    generate_board_full_signoff_report,
)


def test_board_full_signoff_report_mini_2layer() -> None:
    rep = generate_board_full_signoff_report("tests/fixtures/public/mini_2layer.epro2")
    assert rep["board"] == "mini_2layer.epro2"
    assert rep["all_conservation_passed"] is True
    assert "PASS" in rep["markdown"]
    parsed = json.loads(rep["json_text"])
    assert parsed["all_conservation_passed"] is True


def test_board_full_signoff_report_mini_4layer() -> None:
    rep = generate_board_full_signoff_report("tests/fixtures/public/mini_4layer.eprj3")
    assert rep["board"] == "mini_4layer.eprj3"
    assert rep["all_conservation_passed"] is True
    assert rep["vibration"]["f_num_hz"][0] > 0.0
    assert "mini_4layer.eprj3" in rep["markdown"]
