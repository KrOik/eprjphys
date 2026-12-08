"""Unit tests for power-intent.yaml netlist drafting and PatchGate DRC rollback."""

from __future__ import annotations

from pathlib import Path

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.core.intent import (
    draft_power_intent_from_netlist,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.patching.gate import PatchGate
from eprjphys.patching.models import AdditivePatch, PatchKind


class _MockBoardAdapter:
    def __init__(self, fail_on_patch: bool) -> None:
        self._fail_on_patch = fail_on_patch
        self.applied: list[str] = []
        self.rolled_back: list[str] = []

    def load_board(self, project_path: Path) -> BoardGeometry:
        return BoardGeometry(name=project_path.stem)

    def apply_patch(self, patch: AdditivePatch) -> None:
        self.applied.append(patch.patch_id)

    def rollback_patch(self, patch: AdditivePatch) -> None:
        self.rolled_back.append(patch.patch_id)
        if patch.patch_id in self.applied:
            self.applied.remove(patch.patch_id)

    def run_drc(self) -> DrcReport:
        if self._fail_on_patch and self.applied:
            return DrcReport(
                passed=False,
                issues=[
                    DrcIssue(
                        rule="clearance",
                        severity="error",
                        message="Trace-to-pad clearance < 0.15 mm after widening",
                        x_mm=12.5,
                        y_mm=8.0,
                        layer="Top",
                    )
                ],
            )
        return DrcReport(passed=True, issues=[])


def test_power_intent_draft_and_yaml_roundtrip(tmp_path: Path) -> None:
    netlist = {
        "GND": ["U1", "U2", "J1", "C1"],
        "VCC_3V3": ["U1", "U2", "C1", "R1"],
        "VBUS_5V": ["J1", "U1"],
        "SPI_CLK": ["U2", "U3"],
    }
    intent = draft_power_intent_from_netlist(netlist)

    assert intent.ground_nets == ["GND"]
    assert [r.net for r in intent.rails] == ["VBUS_5V", "VCC_3V3"]
    assert intent.unconfirmed_count() == 2
    assert all(not r.confirmed for r in intent.rails)

    yaml_path = tmp_path / "power-intent.yaml"
    dump_power_intent(intent, yaml_path)
    yaml_text = yaml_path.read_text(encoding="utf-8")
    assert "Auto-drafted" not in yaml_text
    assert "devices:" not in yaml_text
    assert ": null" not in yaml_text
    assert "\r\n" not in yaml_text

    reloaded = load_power_intent(yaml_path)

    assert reloaded.ground_nets == ["GND"]
    assert len(reloaded.rails) == 2
    assert reloaded.rails[1].nominal_voltage_v == 3.3
    assert all(not r.confirmed for r in reloaded.rails)


def test_patch_gate_applies_clean_patch_and_rolls_back_drc_conflict() -> None:
    patch = AdditivePatch(
        patch_id="p_widen_01",
        kind=PatchKind.WIDEN_TRACE,
        net="VCC_3V3",
        layer="Top",
        params={"target_width_mm": 1.2},
        fallback_advice="Congested BGA escape; switch to 2 oz copper or move rail to inner plane.",
    )

    clean_adapter = _MockBoardAdapter(fail_on_patch=False)
    clean_gate = PatchGate(clean_adapter)

    dry = clean_gate.execute(patch, dry_run=True)
    assert dry.status == "dry_run"
    assert clean_adapter.applied == []

    ok = clean_gate.execute(patch)
    assert ok.status == "applied"
    assert clean_adapter.applied == ["p_widen_01"]
    assert ok.to_compact_dict() == {"patch_id": "p_widen_01", "status": "applied"}

    congested_adapter = _MockBoardAdapter(fail_on_patch=True)
    congested_gate = PatchGate(congested_adapter)
    rolled = congested_gate.execute(patch)

    assert rolled.status == "rolled_back"
    assert rolled.new_drc_errors == 1
    assert congested_adapter.applied == []
    assert congested_adapter.rolled_back == ["p_widen_01"]
    assert rolled.advice is not None and "2 oz" in rolled.advice
    rolled_compact = rolled.to_compact_dict()
    assert rolled_compact["new_drc_errors"] == 1
    assert len(rolled_compact["blocking_issues"]) == 1


def test_patch_gate_rolls_back_on_swapped_drc_issue_and_drc_exception() -> None:
    patch = AdditivePatch(
        patch_id="p_via_02",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="Top",
        params={"x_mm": 5.0, "y_mm": 5.0},
        fallback_advice="Route around keepout.",
    )

    class _SwappedIssueAdapter(_MockBoardAdapter):
        def run_drc(self) -> DrcReport:
            if not self.applied:
                return DrcReport(
                    passed=False,
                    issues=[
                        DrcIssue(rule="silk", severity="error", message="A", x_mm=1.0, y_mm=1.0)
                    ],
                )
            return DrcReport(
                passed=False,
                issues=[
                    DrcIssue(rule="clearance", severity="error", message="B", x_mm=5.0, y_mm=5.0)
                ],
            )

    swapped = _SwappedIssueAdapter(fail_on_patch=False)
    out = PatchGate(swapped).execute(patch)
    assert out.status == "rolled_back"
    assert out.new_drc_errors == 1
    assert swapped.rolled_back == ["p_via_02"]

    class _CrashingDrcAdapter(_MockBoardAdapter):
        def run_drc(self) -> DrcReport:
            if self.applied:
                raise RuntimeError("DRC process crashed")
            return DrcReport(passed=True, issues=[])

    crashing = _CrashingDrcAdapter(fail_on_patch=False)
    out2 = PatchGate(crashing).execute(patch)
    assert out2.status == "rolled_back"
    assert crashing.rolled_back == ["p_via_02"]
    assert out2.advice is not None and "DRC process crashed" in out2.advice
