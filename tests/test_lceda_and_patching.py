"""Unit tests for lceda-pro CLI adapter, full-board return-path scan, patching, and HTML report."""

from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli import (
    LCEDA_API_METHODS,
    LCEDA_TESTED_VERSION,
    LcedaCliAdapter,
    LcedaCliClient,
    LcedaCliCrashError,
    LcedaCliError,
    LcedaCliTimeoutError,
    LcedaValidationError,
    TransactionalPatchResult,
    capture_snapshot,
    compute_sha256,
    diff_drc_reports,
    restore_snapshot,
)
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.generator import (
    DowngradedRecommendation,
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    ThermalHotspot,
    generate_additive_patches,
    snap_mm_to_mil_grid,
    verify_patch_clearance,
)
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.report.html_report import (
    DEFAULT_MODELING_DISCLAIMER,
    BeforeAfterComparison,
    DeviceJunctionTableRow,
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    render_interactive_html_report,
)
from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_ZH
from eprjphys.report.summary import RETURN_PATH_KIND_LABELS
from eprjphys.solvers.return_path import (
    ReturnPathIssueKind,
    is_high_speed_net,
    scan_board_return_paths,
)


def _proc(stdout: str, stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["lceda-pro"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _make_4layer_board() -> BoardGeometry:
    """Create a deterministic 4-layer board with split plane, antipad hole, and keepout."""
    stackup = [
        StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35.0e-6),
        StackupLayer(
            name="Dielectric1", index=2, kind="dielectric", thickness_m=200.0e-6, material="FR4"
        ),
        StackupLayer(name="Inner1_GND", index=3, kind="copper", thickness_m=17.5e-6),
        StackupLayer(
            name="Core", index=4, kind="dielectric", thickness_m=1000.0e-6, material="FR4"
        ),
        StackupLayer(name="Inner2_PWR", index=5, kind="copper", thickness_m=17.5e-6),
        StackupLayer(
            name="Dielectric2", index=6, kind="dielectric", thickness_m=200.0e-6, material="FR4"
        ),
        StackupLayer(name="BottomLayer", index=7, kind="copper", thickness_m=35.0e-6),
    ]
    return BoardGeometry(
        name="demo_4l_board",
        stackup=stackup,
        nets={
            "GND": NetInfo(name="GND", is_ground=True),
            "VCC_3V3": NetInfo(name="VCC_3V3", is_power=True),
            "MIPI_CLK_P": NetInfo(name="MIPI_CLK_P", is_high_speed=True),
            "USB3_TX_N": NetInfo(name="USB3_TX_N"),
            "LED_CTRL": NetInfo(name="LED_CTRL"),
        },
        polygons=[
            # Split GND plane on Inner1_GND: gap at x=18..22 mm + antipad hole at x=30..34, y=8..12
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (18.0, 0.0), (18.0, 30.0), (0.0, 30.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((22.0, 0.0), (50.0, 0.0), (50.0, 30.0), (22.0, 30.0)),
                holes_mm=(((30.0, 8.0), (34.0, 8.0), (34.0, 12.0), (30.0, 12.0)),),
            ),
            # Solid power pour on Inner2_PWR (with local GND return zone around x=5..15, y=1..9)
            CopperPolygon(
                net="VCC_3V3",
                layer="Inner2_PWR",
                exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 30.0), (0.0, 30.0)),
                holes_mm=(((4.5, 0.5), (15.5, 0.5), (15.5, 9.5), (4.5, 9.5)),),
            ),
            CopperPolygon(
                net="GND",
                layer="Inner2_PWR",
                exterior_mm=((5.0, 1.0), (15.0, 1.0), (15.0, 9.0), (5.0, 9.0)),
            ),
        ],
        traces=[
            # High-speed trace crossing BOTH the split (18..22) and the antipad hole (30..34)
            TraceSegment(
                net="MIPI_CLK_P",
                layer="TopLayer",
                start_mm=(5.0, 10.0),
                end_mm=(45.0, 10.0),
                width_mm=0.2,
            ),
            # Power trace on TopLayer with plenty of free space for widening
            TraceSegment(
                net="VCC_3V3",
                layer="TopLayer",
                start_mm=(5.0, 24.0),
                end_mm=(25.0, 24.0),
                width_mm=0.5,
            ),
            # Low-speed trace that should not be auto-scanned as high-speed
            TraceSegment(
                net="LED_CTRL",
                layer="TopLayer",
                start_mm=(5.0, 15.0),
                end_mm=(45.0, 15.0),
                width_mm=0.2,
            ),
        ],
        vias=[
            # High-speed layer transition without nearby GND stitching via
            Via(
                net="USB3_TX_N",
                x_mm=10.0,
                y_mm=5.0,
                drill_mm=0.25,
                pad_mm=0.5,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
            # Overloaded power via
            Via(
                net="VCC_3V3",
                x_mm=25.0,
                y_mm=24.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="Inner2_PWR",
            ),
        ],
        pads=[
            Pad(
                refdes="U1",
                pin="EP",
                net="GND",
                layer="TopLayer",
                x_mm=40.0,
                y_mm=22.0,
                width_mm=3.0,
                height_mm=3.0,
            ),
        ],
        keepouts=[],
    )


# ---------------------------------------------------------------------------
# 1. LcedaCliClient parsing, errors, DRC diff, and transactional rollback
# ---------------------------------------------------------------------------


def test_lceda_cli_client_validate_session_and_drc_parsing(tmp_path: Path) -> None:
    epcb2 = tmp_path / "board.epcb2"
    epcb2.write_text('{"type":"DOCHEAD"}||{}|\n', encoding="utf-8")
    recorded_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(list(cmd))
        sub = cmd[1:3]
        if sub == ["format", "validate"]:
            payload = {
                "ok": True,
                "value": {
                    "ok": False,
                    "summary": {"error": 1, "warning": 1, "info": 0},
                    "problems": [
                        {
                            "severity": "error",
                            "code": "COMPANION_MISSING",
                            "message": "Missing META record",
                            "fileLine": 1,
                            "field": "META",
                            "hint": "Add META row",
                            "type": "DOCHEAD",
                            "id": "",
                        }
                    ],
                },
                "logs": [],
                "durationMs": 42,
            }
            return _proc(json.dumps(payload))
        if cmd[1] == "open":
            return _proc(json.dumps({"ok": True, "value": {"session": "sess-7"}, "logs": []}))
        if sub == ["session", "close"]:
            return _proc(json.dumps({"ok": True, "value": True, "logs": []}))
        if cmd[1] == "invoke":
            return _proc(
                json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "state": "failed",
                            "totalCount": 1,
                            "failedItems": 0,
                            "violations": [
                                {
                                    "ruleName": "Clearance",
                                    "errorType": "track_to_pad",
                                    "layerIds": [1],
                                    "position": {"x": 1000.0, "y": 500.0},
                                    "obj1": "e10",
                                    "obj1Type": "LINE",
                                    "obj2": "p2",
                                    "obj2Type": "PAD",
                                    "explanation": "Clearance < 6 mil",
                                    "globalIndex": "g1",
                                }
                            ],
                        },
                        "logs": [],
                    }
                )
            )
        return _proc(json.dumps({"ok": True, "value": None, "logs": []}))

    client = LcedaCliClient(runner=fake_runner, timeout_s=10.0)
    val = client.validate_format(epcb2)
    assert val.ok is False
    assert val.error_count == 1
    assert val.problems[0].code == "COMPANION_MISSING"
    assert val.problems[0].file_line == 1

    sid = client.open_session(tmp_path, headless=True)
    assert sid == "sess-7"

    drc = client.run_detailed_drc(sid)
    assert drc.passed is False
    assert drc.error_count == 1
    assert math.isclose(drc.issues[0].x_mm or 0.0, 1000.0 * MIL_TO_MM, abs_tol=1e-6)
    assert math.isclose(drc.issues[0].y_mm or 0.0, 500.0 * MIL_TO_MM, abs_tol=1e-6)
    assert drc.issues[0].layer == "1"

    assert client.close_session(sid, destroy=True) is True
    assert any("--destroy" in cmd and "true" in cmd for cmd in recorded_cmds)
    assert LCEDA_TESTED_VERSION == "4.1.126"
    assert LCEDA_API_METHODS["pour_rebuild_all"] == "eda.pcb_PrimitivePour.rebuildAllCopperRegions"


def test_lceda_cli_timeout_crash_and_incomplete_drc_rejected() -> None:
    def timeout_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 1.0))

    with pytest.raises(LcedaCliTimeoutError):
        LcedaCliClient(runner=timeout_runner, timeout_s=1.0).doctor()

    def corrupt_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _proc("not-json-at-all", stderr="segfault", returncode=139)

    with pytest.raises(LcedaCliCrashError):
        LcedaCliClient(runner=corrupt_runner).doctor()

    def incomplete_drc_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _proc(
            json.dumps(
                {
                    "ok": True,
                    "value": {
                        "state": "incomplete",
                        "totalCount": 0,
                        "failedItems": 2,
                        "violations": [],
                    },
                }
            )
        )

    rep = LcedaCliClient(runner=incomplete_drc_runner).run_detailed_drc("s1")
    assert rep.passed is False
    assert any(i.rule == "INCOMPLETE_RESULT" for i in rep.issues)


def test_drc_diff_detects_new_issue_even_with_same_error_count() -> None:
    base = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="Old issue A",
                x_mm=1.0,
                y_mm=2.0,
                layer="1",
            )
        ],
    )
    after = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="New issue B",
                x_mm=9.0,
                y_mm=8.0,
                layer="1",
            )
        ],
    )
    assert base.error_count == after.error_count == 1
    new_issues = diff_drc_reports(base, after)
    assert len(new_issues) == 1
    assert new_issues[0].message == "New issue B"


def test_transactional_adapter_rolls_back_snapshot_on_drc_and_validation_failure(
    tmp_path: Path,
) -> None:
    epcb2 = tmp_path / "sample.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")
    orig_sha = compute_sha256(epcb2.read_bytes())

    patch = AdditivePatch(
        patch_id="p_via_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="Inner1_GND",
        params={"x_mm": 17.5, "y_mm": 10.5, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert stitching via and reroute signal.",
    )

    # Case A: DRC introduces a new clearance violation -> snapshot MUST be restored!
    drc_calls = {"n": 0}
    undo_called = {"flag": False}

    session_counter = {"n": 0}

    def drc_fail_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "open":
            session_counter["n"] += 1
            return _proc(json.dumps({"ok": True, "value": {"session": f"owned-{session_counter['n']}"}}))
        if cmd[1:3] == ["session", "close"] or cmd[1:3] == ["session", "abort"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        if cmd[1:3] == ["format", "validate"]:
            return _proc(
                json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "ok": True,
                            "summary": {"error": 0, "warning": 0, "info": 0},
                            "problems": [],
                        },
                    }
                )
            )
        if cmd[1] == "invoke":
            code = cmd[cmd.index("--code") + 1] if "--code" in cmd else ""
            if "getAllPcbsInfo" in code:
                return _proc(json.dumps({"ok": True, "value": True}))
            if "checkDetailed" in code:
                drc_calls["n"] += 1
                if drc_calls["n"] != 2:
                    return _proc(
                        json.dumps(
                            {
                                "ok": True,
                                "value": {
                                    "state": "passed",
                                    "totalCount": 0,
                                    "failedItems": 0,
                                    "violations": [],
                                },
                            }
                        )
                    )
                return _proc(
                    json.dumps(
                        {
                            "ok": True,
                            "value": {
                                "state": "failed",
                                "totalCount": 1,
                                "failedItems": 0,
                                "violations": [
                                    {
                                        "ruleName": "ViaClearance",
                                        "errorType": "clearance",
                                        "layerIds": [1],
                                        "position": {"x": 689.0, "y": 413.0},
                                        "obj1": "v_new",
                                        "obj1Type": "VIA",
                                        "obj2": "t1",
                                        "obj2Type": "LINE",
                                        "explanation": "Via too close to trace",
                                        "globalIndex": "g9",
                                    }
                                ],
                            },
                        }
                    )
                )
            if "rebuildAllCopperRegions" in code:
                return _proc(json.dumps({"ok": True, "value": {"count": 2}}))
            if "undoLastCommandGroup" in code:
                undo_called["flag"] = True
                return _proc(json.dumps({"ok": True, "value": True}))
            return _proc(json.dumps({"ok": True, "value": {"applied": True}}))
        return _proc(json.dumps({"ok": True, "value": True}))

    def mutate_disk(path: Path, _: AdditivePatch) -> None:
        path.write_text(original_text + '{"type":"VIA","id":"v_new"}||{}|\n', encoding="utf-8")

    adapter = LcedaCliAdapter(
        LcedaCliClient(runner=drc_fail_runner),
        project_path=epcb2,
        epcb2_path=epcb2,
    )
    res = adapter.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res.status == "rolled_back"
    assert res.rollback_verified is True
    assert res.repour_count == 2
    assert len(res.new_drc_issues) == 1
    assert session_counter["n"] == 3
    assert adapter.session_id == "owned-3"
    assert compute_sha256(epcb2.read_bytes()) == orig_sha
    assert epcb2.read_text(encoding="utf-8") == original_text

    # Case B: format validate fails -> snapshot restored BEFORE repour/DRC
    val_session_counter = {"n": 0}

    def validate_fail_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "open":
            val_session_counter["n"] += 1
            return _proc(json.dumps({"ok": True, "value": {"session": f"val-owned-{val_session_counter['n']}"}}))
        if cmd[1:3] == ["session", "close"] or cmd[1:3] == ["session", "abort"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        if cmd[1:3] == ["format", "validate"]:
            return _proc(
                json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "ok": False,
                            "summary": {"error": 1, "warning": 0, "info": 0},
                            "problems": [
                                {"severity": "error", "code": "BAD_JSON", "message": "Corrupt line"}
                            ],
                        },
                    }
                )
            )
        if cmd[1] == "invoke":
            code = cmd[cmd.index("--code") + 1] if "--code" in cmd else ""
            if "getAllPcbsInfo" in code:
                return _proc(json.dumps({"ok": True, "value": True}))
        return _proc(
            json.dumps(
                {
                    "ok": True,
                    "value": {
                        "state": "passed",
                        "totalCount": 0,
                        "failedItems": 0,
                        "violations": [],
                    },
                }
            )
        )

    adapter_val = LcedaCliAdapter(
        LcedaCliClient(runner=validate_fail_runner),
        project_path=epcb2,
        epcb2_path=epcb2,
    )
    res_val = adapter_val.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res_val.status == "validation_failed"
    assert res_val.validation_ok is False
    assert res_val.rollback_verified is True
    assert val_session_counter["n"] == 2
    assert adapter_val.session_id == "val-owned-2"
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # Verify standalone capture/restore snapshot SHA-256 helper
    snap = capture_snapshot(epcb2)
    epcb2.write_text("CORRUPTED", encoding="utf-8")
    assert restore_snapshot(snap) is True
    assert epcb2.read_text(encoding="utf-8") == original_text


def test_transactional_rollback_handles_exceptions_locks_no_snapshot_and_apply_leak(
    enable_trace_widening,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epcb2 = tmp_path / "locked.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u2"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")
    orig_sha = compute_sha256(epcb2.read_bytes())

    patch = AdditivePatch(
        patch_id="p_safe_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="Inner1_GND",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Fallback advice text.",
    )

    ok_session_n = {"n": 0}

    def ok_drc_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "open":
            ok_session_n["n"] += 1
            return _proc(json.dumps({"ok": True, "value": {"session": f"ok-owned-{ok_session_n['n']}"}}))
        if cmd[1:3] == ["session", "close"] or cmd[1:3] == ["session", "abort"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        if cmd[1] == "invoke":
            code = cmd[cmd.index("--code") + 1] if "--code" in cmd else ""
            if "checkDetailed" in code:
                return _proc(
                    json.dumps(
                        {
                            "ok": True,
                            "value": {
                                "state": "passed",
                                "totalCount": 0,
                                "failedItems": 0,
                                "violations": [],
                            },
                        }
                    )
                )
        return _proc(json.dumps({"ok": True, "value": True}))

    # 1a. patch_writer mutates disk then raises ValueError -> caught & disk restored!
    def bad_writer(path: Path, _: AdditivePatch) -> None:
        path.write_text("PARTIAL_CORRUPT_WRITE", encoding="utf-8")
        raise ValueError("Invalid record payload")

    adapter1 = LcedaCliAdapter(
        LcedaCliClient(runner=ok_drc_runner),
        project_path=epcb2,
        epcb2_path=epcb2,
    )
    res_err = adapter1.apply_patch_transactionally(patch, patch_writer=bad_writer)
    assert res_err.status == "cli_error"
    assert res_err.rollback_verified is True
    assert "ValueError" in res_err.message
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 1b. Malformed patch params (KeyError) -> caught cleanly as cli_error, no crash
    bad_patch = AdditivePatch(
        patch_id="p_bad_params",
        kind=PatchKind.WIDEN_TRACE,
        net="VCC",
        layer="TopLayer",
        params={},
    )
    res_key = adapter1.apply_patch_transactionally(bad_patch)
    assert res_key.status == "cli_error"
    assert "KeyError" in res_key.message

    # 2 & 3. DRC fail without snapshot -> rollback_verified MUST be False (never over-claim)
    drc_calls = {"n": 0}

    def drc_regresses_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "invoke":
            code = cmd[cmd.index("--code") + 1] if "--code" in cmd else ""
            if "checkDetailed" in code:
                drc_calls["n"] += 1
                if drc_calls["n"] != 2:
                    return _proc(
                        json.dumps(
                            {
                                "ok": True,
                                "value": {
                                    "state": "passed",
                                    "totalCount": 0,
                                    "failedItems": 0,
                                    "violations": [],
                                },
                            }
                        )
                    )
                return _proc(
                    json.dumps(
                        {
                            "ok": True,
                            "value": {
                                "state": "failed",
                                "totalCount": 1,
                                "failedItems": 0,
                                "violations": [
                                    {
                                        "ruleName": "Clearance",
                                        "errorType": "clearance",
                                        "layerIds": [1],
                                        "position": {"x": 100.0, "y": 100.0},
                                        "obj1": "v1",
                                        "obj1Type": "VIA",
                                        "explanation": "New violation",
                                        "globalIndex": "g1",
                                    }
                                ],
                            },
                        }
                    )
                )
            if "rebuildAllCopperRegions" in code:
                return _proc(json.dumps({"ok": True, "value": {"count": 1}}))
        return _proc(json.dumps({"ok": True, "value": True}))

    adapter_nosnap = LcedaCliAdapter(
        LcedaCliClient(runner=drc_regresses_runner),
        epcb2_path=None,
        session_id="sess-2",
    )
    res_nosnap = adapter_nosnap.apply_patch_transactionally(patch)
    assert res_nosnap.status == "uncertain"
    assert res_nosnap.rollback_verified is False

    # 2b. Windows PermissionError on os.replace during rollback -> uncertain + rollback_verified=False
    drc_calls["n"] = 0
    adapter_locked = LcedaCliAdapter(
        LcedaCliClient(runner=drc_regresses_runner),
        epcb2_path=epcb2,
        session_id="sess-3",
    )

    def _raise_perm(src: Any, dst: Any) -> None:
        raise PermissionError("File locked by editor process")

    monkeypatch.setattr("eprjphys.adapters.lceda_cli.os.replace", _raise_perm)
    res_locked = adapter_locked.apply_patch_transactionally(patch)
    assert res_locked.status == "uncertain"
    assert res_locked.rollback_verified is False
    assert "PermissionError" in res_locked.message
    monkeypatch.undo()

    # 4. apply_patch failing mid-flight pops _snapshots (no leak) & restores mutated disk
    def invoke_fail_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "invoke":
            epcb2.write_text("MUTATED_BEFORE_CRASH", encoding="utf-8")
            return _proc("", stderr="editor crashed", returncode=1)
        return _proc(json.dumps({"ok": True, "value": True}))

    adapter_leak = LcedaCliAdapter(
        LcedaCliClient(runner=invoke_fail_runner),
        epcb2_path=epcb2,
        session_id="sess-4",
    )
    with pytest.raises(LcedaCliCrashError):
        adapter_leak.apply_patch(patch)
    assert patch.patch_id not in adapter_leak._snapshots
    assert compute_sha256(epcb2.read_bytes()) == orig_sha


def test_transactional_adapter_rejects_incomplete_baseline_and_after_drc(
    tmp_path: Path,
) -> None:
    epcb2 = tmp_path / "incomplete_drc.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u3"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")
    orig_sha = compute_sha256(epcb2.read_bytes())

    patch = AdditivePatch(
        patch_id="p_via_inc_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="Inner1_GND",
        params={"x_mm": 12.0, "y_mm": 12.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert stitching via.",
    )
    incomplete_report = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="INCOMPLETE_RESULT",
                severity="error",
                message="DRC reported 2 failed item(s)",
            )
        ],
    )
    contradictory_report = DrcReport(passed=False, issues=[])
    clean_report = DrcReport(passed=True, issues=[])
    preexisting_error_report = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="Pre-existing clearance issue",
                x_mm=1.0,
                y_mm=1.0,
                layer="1",
            )
        ],
    )

    class _StubTxClient:
        def __init__(self, reports: list[DrcReport]) -> None:
            self._reports = iter(reports)
            self.save_calls = 0
            self.invoke_labels: list[str] = []
            self.opened_sessions: list[str] = []
            self.closed_sessions: list[str] = []

        def open_session(self, project_path: Any, *, headless: bool = True) -> str:
            sid = f"stub-owned-{len(self.opened_sessions) + 1}"
            self.opened_sessions.append(sid)
            return sid

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.closed_sessions.append(sid)
            return True

        def abort_session(self, sid: str) -> bool:
            self.closed_sessions.append(f"abort:{sid}")
            return True

        def run_detailed_drc(self, sid: str) -> DrcReport:
            return next(self._reports)

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoke_labels.append(method)
            return type("Resp", (), {"ok": True, "value": True})()

        def save_document(self, sid: str) -> bool:
            self.save_calls += 1
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

    writer_calls = {"n": 0}

    def mutate_disk(path: Path, _: AdditivePatch) -> None:
        writer_calls["n"] += 1
        path.write_text(original_text + '{"type":"VIA","id":"v_inc"}||{}|\n', encoding="utf-8")

    # 1. Both baseline and after return INCOMPLETE_RESULT -> blocked before write or save
    client1 = _StubTxClient([incomplete_report, incomplete_report])
    adapter1 = LcedaCliAdapter(client1, project_path=epcb2, epcb2_path=epcb2)
    res1 = adapter1.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res1.status == "cli_error"
    assert res1.validation_ok is False
    assert "Incomplete baseline DRC" in res1.message
    assert writer_calls["n"] == 0
    assert client1.save_calls == 0
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 2. Baseline passed=False with issues=[] on editor path -> no invoke, no save
    client2 = _StubTxClient([contradictory_report])
    adapter2 = LcedaCliAdapter(client2, epcb2_path=epcb2, session_id="sess-inc-2")
    res2 = adapter2.apply_patch_transactionally(patch)
    assert res2.status == "cli_error"
    assert res2.validation_ok is False
    assert client2.invoke_labels == []
    assert client2.save_calls == 0
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 3. Clean baseline + post-patch INCOMPLETE_RESULT -> rolled_back, snapshot restored, rebuilt clean session, no save
    client3 = _StubTxClient([clean_report, incomplete_report, clean_report])
    adapter3 = LcedaCliAdapter(client3, project_path=epcb2, epcb2_path=epcb2)
    res3 = adapter3.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res3.status == "rolled_back"
    assert res3.rollback_verified is True
    assert client3.save_calls == 0
    assert len(client3.opened_sessions) == 3
    assert len(client3.closed_sessions) == 2
    assert adapter3.session_id == "stub-owned-3"
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 4. Clean baseline + post-patch passed=False & issues=[] -> rolled_back, snapshot restored, rebuilt clean session
    client4 = _StubTxClient([clean_report, contradictory_report, clean_report])
    adapter4 = LcedaCliAdapter(client4, project_path=epcb2, epcb2_path=epcb2)
    res4 = adapter4.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res4.status == "rolled_back"
    assert res4.rollback_verified is True
    assert client4.save_calls == 0
    assert len(client4.opened_sessions) == 3
    assert len(client4.closed_sessions) == 2
    assert adapter4.session_id == "stub-owned-3"
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 5. Pre-existing error + post-patch passed=False & issues=[] -> rolled_back, rebuilt clean session, no save
    client5 = _StubTxClient([preexisting_error_report, contradictory_report, preexisting_error_report])
    adapter5 = LcedaCliAdapter(client5, project_path=epcb2, epcb2_path=epcb2)
    res5 = adapter5.apply_patch_transactionally(patch, patch_writer=mutate_disk)
    assert res5.status == "rolled_back"
    assert res5.rollback_verified is True
    assert client5.save_calls == 0
    assert len(client5.opened_sessions) == 3
    assert len(client5.closed_sessions) == 2
    assert adapter5.session_id == "stub-owned-3"
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 6. No snapshot + post-patch passed=False & issues=[] -> uncertain, rollback_verified=False
    client6 = _StubTxClient([clean_report, contradictory_report])
    adapter6 = LcedaCliAdapter(client6, epcb2_path=None, session_id="sess-inc-6")
    res6 = adapter6.apply_patch_transactionally(patch)
    assert res6.status == "uncertain"
    assert res6.rollback_verified is False
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in client6.invoke_labels
    assert client6.save_calls == 1  # only the pre-validate save; final commit save skipped


def test_owned_session_activates_target_before_drc_and_mutation(tmp_path: Path) -> None:
    epcb2 = tmp_path / "target.epcb2"
    epcb2.write_text(
        '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-uuid-42"}|\n',
        encoding="utf-8",
    )
    patch = AdditivePatch(
        patch_id="p_act_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 5.0, "y_mm": 6.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    class _RecordingClient:
        def __init__(self) -> None:
            self.events: list[tuple[str, Any]] = []

        def open_session(self, project_path: Any, *, headless: bool = True) -> str:
            self.events.append(("open_session", headless))
            return "owned-sess-1"

        def close_session(self, sid: str, *, destroy: bool = True) -> None:
            self.events.append(("close_session", sid))

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            uuid_val = args.get("uuid") if isinstance(args, dict) else None
            self.events.append(("invoke", (method, uuid_val)))
            return type("Resp", (), {"ok": True, "value": True})()

        def run_detailed_drc(self, sid: str) -> DrcReport:
            self.events.append(("drc", sid))
            return DrcReport(passed=True, issues=[])

        def rebuild_copper_pours(self, sid: str) -> int:
            self.events.append(("repour", sid))
            return 1

        def save_document(self, sid: str) -> bool:
            self.events.append(("save", sid))
            return True

        def validate_format(self, path: Path) -> Any:
            self.events.append(("validate", path.name))
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    # 1. apply_patch activates target before invoking mutation
    c1 = _RecordingClient()
    a1 = LcedaCliAdapter(c1, project_path=epcb2, epcb2_path=epcb2, headless=True)
    a1.apply_patch(patch)
    labels1 = [e[1][0] if e[0] == "invoke" else e[0] for e in c1.events]
    assert labels1.index("open_session") < labels1.index("stitch:activate")
    assert labels1.index("stitch:activate") < labels1.index("patch:add_stitching_via")
    assert ("invoke", ("stitch:activate", "pcb-uuid-42")) in c1.events

    # 2. apply_patch_transactionally activates target before baseline DRC and mutation
    c2 = _RecordingClient()
    a2 = LcedaCliAdapter(c2, project_path=epcb2, epcb2_path=epcb2, headless=True)
    res = a2.apply_patch_transactionally(patch)
    assert res.status == "applied"
    labels2 = [e[1][0] if e[0] == "invoke" else e[0] for e in c2.events]
    assert labels2.index("open_session") < labels2.index("stitch:activate")
    assert labels2.index("stitch:activate") < labels2.index("drc")
    assert labels2.index("drc") < labels2.index("patch:add_stitching_via")
    assert ("invoke", ("stitch:activate", "pcb-uuid-42")) in c2.events


def test_save_document_false_fails_and_rolls_back(tmp_path: Path) -> None:
    epcb2 = tmp_path / "save_fail.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-save-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8")
    orig_sha = compute_sha256(epcb2.read_bytes())

    patch = AdditivePatch(
        patch_id="p_save_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 4.0, "y_mm": 4.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    class _SaveFailClient:
        def __init__(self, save_results: list[bool]) -> None:
            self._save_results = iter(save_results)
            self.invoked: list[str] = []

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            if method.startswith("patch:"):
                epcb2.write_text(original_text + '{"type":"VIA"}||{}|\n', encoding="utf-8")
            return type("Resp", (), {"ok": True, "value": True})()

        def run_detailed_drc(self, sid: str) -> DrcReport:
            return DrcReport(passed=True, issues=[])

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def save_document(self, sid: str) -> bool:
            return next(self._save_results)

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    # 1. apply_patch raises and rolls back when save_document returns False
    c_direct = _SaveFailClient([False])
    a_direct = LcedaCliAdapter(c_direct, epcb2_path=epcb2, session_id="s-save-1")
    with pytest.raises(LcedaCliError, match="Document save failed"):
        a_direct.apply_patch(patch)
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in c_direct.invoked
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 2. apply_patch_transactionally fails & rolls back when first (pre-validate) save returns False
    c_tx1 = _SaveFailClient([False])
    a_tx1 = LcedaCliAdapter(c_tx1, epcb2_path=epcb2, session_id="s-save-2")
    res1 = a_tx1.apply_patch_transactionally(patch)
    assert res1.status != "applied"
    assert res1.status == "cli_error"
    assert res1.rollback_verified is True
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in c_tx1.invoked
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 3. apply_patch_transactionally fails & rolls back when second (commit) save returns False
    c_tx2 = _SaveFailClient([True, False])
    a_tx2 = LcedaCliAdapter(c_tx2, epcb2_path=epcb2, session_id="s-save-3")
    res2 = a_tx2.apply_patch_transactionally(patch)
    assert res2.status != "applied"
    assert res2.status == "cli_error"
    assert res2.rollback_verified is True
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in c_tx2.invoked
    assert compute_sha256(epcb2.read_bytes()) == orig_sha


def test_uncertain_rollback_isolates_adapter_and_halts_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "batch_uncertain.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-unc-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8")

    p1 = AdditivePatch(
        patch_id="p_unc_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert via 1.",
    )
    p2 = AdditivePatch(
        patch_id="p_unc_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 20.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert via 2.",
    )
    clean_drc = DrcReport(passed=True, issues=[])
    bad_drc = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="Short circuit",
                x_mm=10.0,
                y_mm=10.0,
                layer="1",
            )
        ],
    )

    class _UndoFailClient:
        def __init__(self, *, undo_raises: bool = False) -> None:
            self._undo_raises = undo_raises
            self._reports = iter([clean_drc, bad_drc, clean_drc, clean_drc])
            self.invoked: list[str] = []
            self.save_calls = 0

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            if method == LCEDA_API_METHODS["doc_undo_last_command_group"]:
                if self._undo_raises:
                    raise LcedaCliError("undo crashed")
                return type("Resp", (), {"ok": True, "value": False})()
            if method.startswith("patch:"):
                epcb2.write_text(original_text + '{"type":"VIA"}||{}|\n', encoding="utf-8")
            return type("Resp", (), {"ok": True, "value": True})()

        def run_detailed_drc(self, sid: str) -> DrcReport:
            return next(self._reports)

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def save_document(self, sid: str) -> bool:
            self.save_calls += 1
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    # 1. Failed editor undo + failed disk restore -> uncertain, adapter isolated
    def _raise_perm(src: Any, dst: Any) -> None:
        raise PermissionError("Locked during restore")

    monkeypatch.setattr("eprjphys.adapters.lceda_cli.os.replace", _raise_perm)
    c1 = _UndoFailClient(undo_raises=True)
    a1 = LcedaCliAdapter(c1, epcb2_path=epcb2, session_id="s-unc-1")
    r1 = a1.apply_patch_transactionally(p1)
    assert r1.status == "uncertain"
    assert r1.rollback_verified is False
    compact = r1.to_compact_dict()
    assert compact["status"] == "uncertain"
    assert compact["rollback_verified"] is False

    # Subsequent calls on the isolated adapter refuse to write
    calls_before = len(c1.invoked)
    r_follow = a1.apply_patch_transactionally(p2)
    assert r_follow.status == "uncertain"
    assert r_follow.rollback_verified is False
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        a1.apply_patch(p2)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        a1.apply_batch_patches_with_prune([p2])
    assert len(c1.invoked) == calls_before
    monkeypatch.undo()

    # 2. apply_patches_transactionally halts immediately on uncertain and never commits p2
    epcb2.write_text(original_text, encoding="utf-8")
    c2 = _UndoFailClient(undo_raises=False)
    a2 = LcedaCliAdapter(c2, epcb2_path=epcb2, session_id="s-unc-2")
    summary = apply_patches_transactionally(epcb2, [p1, p2], apply=True, adapter=a2)
    assert summary["applied"] is False
    assert summary["apply_status"] == "apply_failed"
    assert summary["applied_count"] == 0
    assert summary["rolled_back_count"] == 0
    assert summary["failed_count"] == 2
    assert len(summary["patch_results"]) == 1
    assert summary["patch_results"][0]["status"] == "uncertain"
    assert summary["patch_results"][0]["rollback_verified"] is False
    assert c2.invoked.count("patch:add_stitching_via") == 1

    # 3. TransactionalPatchResult.to_compact_dict retains rollback_verified=False on uncertain
    unc_res = TransactionalPatchResult(
        patch_id="p_compact_unc",
        status="uncertain",
        validation_ok=False,
        rollback_verified=False,
        message="Rollback unverified",
    )
    unc_dict = unc_res.to_compact_dict()
    assert unc_dict["status"] == "uncertain"
    assert "rollback_verified" in unc_dict
    assert unc_dict["rollback_verified"] is False


@pytest.mark.parametrize(
    ("failure_mode", "expected_exc"),
    [
        ("undo_false", LcedaCliError),
        ("undo_raises", LcedaCliError),
        ("restore_false", LcedaCliCrashError),
        ("restore_oserror", OSError),
    ],
)
def test_rollback_patch_fences_all_failure_modes_and_blocks_followup_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
    expected_exc: type[Exception],
) -> None:
    from eprjphys.patching.gate import PatchGate

    epcb2 = tmp_path / f"rollback_{failure_mode}.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-rb-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8")

    p1 = AdditivePatch(
        patch_id="p_rb_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert via 1.",
    )
    p2 = AdditivePatch(
        patch_id="p_rb_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 20.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert via 2.",
    )

    class _RollbackClient:
        def __init__(self) -> None:
            self.invoked: list[str] = []
            self.save_calls = 0

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            if method == LCEDA_API_METHODS["doc_undo_last_command_group"]:
                if failure_mode == "undo_raises":
                    raise LcedaCliError("editor undo crashed")
                if failure_mode == "undo_false":
                    return type("Resp", (), {"ok": True, "value": False})()
                return type("Resp", (), {"ok": True, "value": True})()
            if method.startswith("patch:"):
                epcb2.write_text(original_text + '{"type":"VIA"}||{}|\n', encoding="utf-8")
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def save_document(self, sid: str) -> bool:
            self.save_calls += 1
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

        def run_detailed_drc(self, sid: str) -> DrcReport:
            return DrcReport(passed=True, issues=[])

    # 1. Direct rollback_patch call sets _uncertain, attempts best-effort cleanup, raises, and blocks follow-up writes
    client = _RollbackClient()
    adapter = LcedaCliAdapter(client, epcb2_path=epcb2, session_id="s-rb-direct")
    adapter.apply_patch(p1)
    assert client.save_calls == 1
    assert p1.patch_id in adapter._snapshots

    if failure_mode == "restore_false":
        monkeypatch.setattr("eprjphys.adapters.lceda_cli.restore_snapshot", lambda _snap: False)
    elif failure_mode == "restore_oserror":

        def _raise_perm(_src: Any, _dst: Any) -> None:
            raise PermissionError("file locked during restore")

        monkeypatch.setattr("eprjphys.adapters.lceda_cli.os.replace", _raise_perm)

    with pytest.raises(expected_exc):
        adapter.rollback_patch(p1)

    assert adapter._uncertain is True
    # Best-effort editor undo still ran even when disk snapshot restore failed
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in client.invoked

    # Follow-up apply_patch and rollback_patch are fenced and never save to disk
    saves_before = client.save_calls
    invokes_before = len(client.invoked)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.apply_patch(p2)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.rollback_patch(p2)
    assert client.save_calls == saves_before
    assert len(client.invoked) == invokes_before

    # 2. PatchGate._safe_rollback observes the raised error and records write uncertainty
    epcb2.write_text(original_text, encoding="utf-8")
    gate_client = _RollbackClient()
    gate_adapter = LcedaCliAdapter(gate_client, epcb2_path=epcb2, session_id="s-rb-gate")
    gate_adapter.apply_patch(p1)
    gate = PatchGate(gate_adapter, target_id=f"pcb-{failure_mode}")
    err = gate._safe_rollback(p1, DrcReport(passed=True, issues=[]))
    assert err is not None
    assert gate_adapter._uncertain is True
    assert gate.guard.is_isolated(f"pcb-{failure_mode}") is True


def test_rollback_patch_succeeds_cleanly_when_restore_and_undo_pass(tmp_path: Path) -> None:
    epcb2 = tmp_path / "rollback_ok.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-rb-ok"}|\n'
    epcb2.write_text(original_text, encoding="utf-8")
    orig_sha = compute_sha256(epcb2.read_bytes())

    p1 = AdditivePatch(
        patch_id="p_rb_ok_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert via.",
    )

    class _OkClient:
        def __init__(self) -> None:
            self.invoked: list[str] = []

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            if method.startswith("patch:"):
                epcb2.write_text(original_text + '{"type":"VIA"}||{}|\n', encoding="utf-8")
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def save_document(self, sid: str) -> bool:
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    client = _OkClient()
    adapter = LcedaCliAdapter(client, epcb2_path=epcb2, session_id="s-rb-ok")
    adapter.apply_patch(p1)
    assert adapter.rollback_patch(p1) is None
    assert adapter._uncertain is False
    assert compute_sha256(epcb2.read_bytes()) == orig_sha
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] in client.invoked
    # Adapter remains unfenced for subsequent patches
    adapter.apply_patch(p1)


def test_owned_session_rollback_rebuilds_session_and_prevents_undo_desync_bleed(
    tmp_path: Path,
) -> None:
    """Two-patch regression: repour desyncs single undo, so owned rollback must rebuild session."""
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "desync_board.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-desync-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")

    patch_bad = AdditivePatch(
        patch_id="patch-1-bad-via",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert bad via at x=10.0.",
    )
    patch_good = AdditivePatch(
        patch_id="patch-2-good-via",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Revert good via at x=20.0.",
    )

    class UndoStackDesyncClient:
        """Simulates LC EDA where repour pushes its own undo step above the via edit."""

        def __init__(self, board_path: Path) -> None:
            self._board_path = board_path
            self._next_sid = 0
            self._sessions: dict[str, dict[str, Any]] = {}
            self.events: list[tuple[str, Any]] = []

        def open_session(self, project_path: Any, *, headless: bool = True) -> str:
            self._next_sid += 1
            sid = f"owned-sess-{self._next_sid}"
            # Load in-memory primitives strictly from the current disk file.
            disk_text = self._board_path.read_text(encoding="utf-8")
            vias = [line for line in disk_text.splitlines() if line.startswith("VIA_AT_")]
            self._sessions[sid] = {"vias": vias, "undo_stack": [], "active": False}
            self.events.append(("open_session", sid))
            return sid

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.events.append(("close_session", (sid, destroy)))
            self._sessions.pop(sid, None)
            return True

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.events.append(("invoke", (sid, method)))
            state = self._sessions[sid]
            if method == "stitch:activate":
                state["active"] = True
                return type("Resp", (), {"ok": True, "value": True})()
            if method.startswith("patch:"):
                x_mm = round(float(args["x"]) * MIL_TO_MM, 1)
                tag = f"VIA_AT_{x_mm}"
                state["vias"].append(tag)
                state["undo_stack"].append(("add_via", tag))
                return type("Resp", (), {"ok": True, "value": True})()
            if method == LCEDA_API_METHODS["doc_undo_last_command_group"]:
                if state["undo_stack"]:
                    op, payload = state["undo_stack"].pop()
                    if op == "add_via" and payload in state["vias"]:
                        state["vias"].remove(payload)
                return type("Resp", (), {"ok": True, "value": True})()
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            self.events.append(("repour", sid))
            # Pushing a separate undo group simulates repour masking the previous via group.
            self._sessions[sid]["undo_stack"].append(("repour", None))
            return 1

        def run_detailed_drc(self, sid: str) -> DrcReport:
            self.events.append(("drc", sid))
            vias = self._sessions[sid]["vias"]
            if "VIA_AT_10.0" in vias:
                return DrcReport(
                    passed=False,
                    issues=[
                        DrcIssue(
                            rule="ShortCircuit",
                            severity="error",
                            message="Short at VIA_AT_10.0",
                            x_mm=10.0,
                            y_mm=10.0,
                            layer="1",
                        )
                    ],
                )
            return DrcReport(passed=True, issues=[])

        def save_document(self, sid: str) -> bool:
            self.events.append(("save", sid))
            vias = self._sessions[sid]["vias"]
            content = original_text + "".join(f"{v}\n" for v in vias)
            self._board_path.write_text(content, encoding="utf-8", newline="\n")
            return True

        def validate_format(self, path: Path) -> Any:
            self.events.append(("validate", path.name))
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    client = UndoStackDesyncClient(epcb2)
    summary = apply_patches_transactionally(
        epcb2,
        [patch_bad, patch_good],
        apply=True,
        client=client,
    )

    assert summary["apply_status"] == "partial_applied"
    assert summary["applied_count"] == 1
    assert summary["rolled_back_count"] == 1
    assert summary["failed_count"] == 0

    res_bad, res_good = summary["patch_results"]
    assert res_bad["patch_id"] == "patch-1-bad-via"
    assert res_bad["status"] == "rolled_back"
    assert res_bad["rollback_verified"] is True

    assert res_good["patch_id"] == "patch-2-good-via"
    assert res_good["status"] == "applied"
    assert res_good.get("baseline_drc_errors", 0) == 0
    assert res_good.get("after_drc_errors", 0) == 0

    # Dirty session 1 was closed and replaced with clean session 2 from the restored snapshot.
    assert ("close_session", ("owned-sess-1", True)) in client.events
    assert ("open_session", "owned-sess-2") in client.events
    assert ("drc", "owned-sess-2") in client.events

    # Final save was followed by validate_format.
    last_save_idx = max(i for i, e in enumerate(client.events) if e[0] == "save")
    last_val_idx = max(i for i, e in enumerate(client.events) if e[0] == "validate")
    assert last_val_idx > last_save_idx

    # Final disk file has only the good via and zero residue from the rejected via.
    final_disk = epcb2.read_text(encoding="utf-8")
    assert "VIA_AT_10.0" not in final_disk
    assert "VIA_AT_20.0" in final_disk


def test_rollback_drc_mismatch_marks_uncertain_isolates_and_halts_batch(
    tmp_path: Path,
) -> None:
    """When post-rollback DRC fails same_drc, adapter becomes uncertain and batch halts."""
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "mismatch_board.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-mm-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")

    p1 = AdditivePatch(
        patch_id="p_mm_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    p2 = AdditivePatch(
        patch_id="p_mm_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    clean_drc = DrcReport(passed=True, issues=[])
    residual_drc = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="Residual violation after rollback",
                x_mm=10.0,
                y_mm=10.0,
                layer="1",
            )
        ],
    )

    class _ResidualViolationClient:
        def __init__(self) -> None:
            self._drc_calls = 0
            self.opened: list[str] = []
            self.closed: list[str] = []
            self.invoked: list[str] = []

        def open_session(self, project_path: Any, *, headless: bool = True) -> str:
            sid = f"owned-mm-{len(self.opened) + 1}"
            self.opened.append(sid)
            return sid

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.closed.append(sid)
            return True

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def run_detailed_drc(self, sid: str) -> DrcReport:
            self._drc_calls += 1
            return clean_drc if self._drc_calls == 1 else residual_drc

        def save_document(self, sid: str) -> bool:
            epcb2.write_text(original_text + "VIA_MUTATED\n", encoding="utf-8")
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    # Case 1: Owned session -> dirty rebuilt session is closed, adapter uncertain, batch halts.
    c_owned = _ResidualViolationClient()
    a_owned = LcedaCliAdapter(c_owned, project_path=epcb2, epcb2_path=epcb2, headless=True)
    summary_owned = apply_patches_transactionally(epcb2, [p1, p2], apply=True, adapter=a_owned)
    assert summary_owned["apply_status"] == "apply_failed"
    assert summary_owned["applied_count"] == 0
    assert summary_owned["rolled_back_count"] == 0
    assert summary_owned["failed_count"] == 2
    assert len(summary_owned["patch_results"]) == 1
    assert summary_owned["patch_results"][0]["status"] == "uncertain"
    assert summary_owned["patch_results"][0]["rollback_verified"] is False
    assert a_owned._uncertain is True
    assert a_owned.session_id is None
    assert c_owned.closed == ["owned-mm-1", "owned-mm-2"]
    assert c_owned.invoked.count("patch:add_stitching_via") == 1

    # Case 2: External session -> caller session is NOT closed, adapter uncertain, batch halts.
    epcb2.write_text(original_text, encoding="utf-8")
    c_ext = _ResidualViolationClient()
    a_ext = LcedaCliAdapter(c_ext, epcb2_path=epcb2, session_id="ext-sess-1")
    summary_ext = apply_patches_transactionally(epcb2, [p1, p2], apply=True, adapter=a_ext)
    assert summary_ext["apply_status"] == "apply_failed"
    assert summary_ext["failed_count"] == 2
    assert summary_ext["patch_results"][0]["status"] == "uncertain"
    assert summary_ext["patch_results"][0]["rollback_verified"] is False
    assert a_ext._uncertain is True
    assert a_ext.session_id == "ext-sess-1"
    assert c_ext.closed == []
    assert c_ext.invoked.count("patch:add_stitching_via") == 1


def test_post_final_save_format_validation_failure_rolls_back(tmp_path: Path) -> None:
    """If validate_format fails after final save_document, reject applied and roll back."""
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "post_save_val.epcb2"
    original_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-psv-1"}|\n'
    epcb2.write_text(original_text, encoding="utf-8", newline="\n")
    orig_sha = compute_sha256(epcb2.read_bytes())

    p1 = AdditivePatch(
        patch_id="p_psv_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 12.0, "y_mm": 12.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    p2 = AdditivePatch(
        patch_id="p_psv_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 22.0, "y_mm": 12.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    class _PostSaveValFailClient:
        def __init__(self, *, rollback_drc_ok: bool) -> None:
            self._rollback_drc_ok = rollback_drc_ok
            self.validate_calls = 0
            self.drc_calls = 0
            self.opened: list[str] = []
            self.closed: list[str] = []

        def open_session(self, project_path: Any, *, headless: bool = True) -> str:
            sid = f"psv-sess-{len(self.opened) + 1}"
            self.opened.append(sid)
            return sid

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.closed.append(sid)
            return True

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 1

        def run_detailed_drc(self, sid: str) -> DrcReport:
            self.drc_calls += 1
            if self.drc_calls == 3 and not self._rollback_drc_ok:
                return DrcReport(
                    passed=False,
                    issues=[
                        DrcIssue(
                            rule="Clearance",
                            severity="error",
                            message="Dirty state after post-save rollback",
                            x_mm=12.0,
                            y_mm=12.0,
                            layer="1",
                        )
                    ],
                )
            return DrcReport(passed=True, issues=[])

        def save_document(self, sid: str) -> bool:
            epcb2.write_text(original_text + "CORRUPT_FINAL_SAVE\n", encoding="utf-8")
            return True

        def validate_format(self, path: Path) -> Any:
            self.validate_calls += 1
            if self.validate_calls == 1:
                return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()
            problem = type("Prob", (), {"message": "Corrupt record after final save"})()
            return type("Val", (), {"ok": False, "error_count": 1, "problems": [problem]})()

    # Case 1: Post-save format check fails, rollback + DRC verification succeeds.
    c_ok = _PostSaveValFailClient(rollback_drc_ok=True)
    a_ok = LcedaCliAdapter(c_ok, project_path=epcb2, epcb2_path=epcb2, headless=True)
    res_ok = a_ok.apply_patch_transactionally(p1)
    assert res_ok.status == "validation_failed"
    assert res_ok.validation_ok is False
    assert res_ok.rollback_verified is True
    assert c_ok.validate_calls == 2
    assert c_ok.drc_calls == 3
    assert c_ok.closed == ["psv-sess-1"]
    assert c_ok.opened == ["psv-sess-1", "psv-sess-2"]
    assert compute_sha256(epcb2.read_bytes()) == orig_sha
    assert epcb2.read_text(encoding="utf-8") == original_text
    a_ok.close()

    # Case 2: Post-save format check fails AND rollback DRC verification fails -> uncertain + halt.
    c_bad = _PostSaveValFailClient(rollback_drc_ok=False)
    a_bad = LcedaCliAdapter(c_bad, project_path=epcb2, epcb2_path=epcb2, headless=True)
    summary = apply_patches_transactionally(epcb2, [p1, p2], apply=True, adapter=a_bad)
    assert summary["apply_status"] == "apply_failed"
    assert summary["applied_count"] == 0
    assert summary["failed_count"] == 2
    assert len(summary["patch_results"]) == 1
    assert summary["patch_results"][0]["status"] == "uncertain"
    assert summary["patch_results"][0]["rollback_verified"] is False
    assert a_bad._uncertain is True
    assert compute_sha256(epcb2.read_bytes()) == orig_sha


def test_batch_halts_on_non_applied_unverified_rollback(tmp_path: Path) -> None:
    """Orchestration loop must halt immediately if any non-applied patch has rollback_verified=False."""
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "batch_halt.epcb2"
    epcb2.write_text('{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-bh-1"}|\n', encoding="utf-8")

    p1 = AdditivePatch(
        patch_id="p_bh_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    p2 = AdditivePatch(
        patch_id="p_bh_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    class _UnverifiedValidationAdapter(LcedaCliAdapter):
        def __init__(self) -> None:
            super().__init__(epcb2_path=epcb2, session_id="ext-bh")
            self.called_ids: list[str] = []

        def apply_patch_transactionally(
            self,
            patch: AdditivePatch,
            *,
            dry_run: bool = False,
            patch_writer: Any = None,
        ) -> TransactionalPatchResult:
            self.called_ids.append(patch.patch_id)
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="validation_failed",
                validation_ok=False,
                rollback_verified=False,
                message="Post-save validation failed without verified rollback.",
            )

    adapter = _UnverifiedValidationAdapter()
    summary = apply_patches_transactionally(epcb2, [p1, p2], apply=True, adapter=adapter)
    assert adapter.called_ids == ["p_bh_1"]
    assert summary["apply_status"] == "apply_failed"
    assert summary["applied_count"] == 0
    assert summary["rolled_back_count"] == 0
    assert summary["failed_count"] == 2
    assert len(summary["patch_results"]) == 1


# ---------------------------------------------------------------------------
# 2. Full-board high-speed return-path scanner
# ---------------------------------------------------------------------------


def test_full_board_return_path_scan_detects_split_antipad_and_layer_transition() -> None:
    board = _make_4layer_board()
    # The bare cutout is still a discontinuity, without evidence of a via.
    bare = scan_board_return_paths(board, field_frequency_hz=None)
    assert sum(c.kind == ReturnPathIssueKind.SPLIT_CROSSING for c in bare.crossings) == 2
    # Supply a real barrel in the cutout before expecting an antipad diagnosis.
    board.vias.append(Via("VCC_3V3", 32.0, 10.5, 1.2, 2.4, "TopLayer", "BottomLayer"))
    assert is_high_speed_net("MIPI_CLK_P", board) is True
    assert is_high_speed_net("USB3_TX_N", board) is True
    assert is_high_speed_net("RGMII_RXD0") is True
    assert is_high_speed_net("HDMI_DP0") is True
    assert is_high_speed_net("DDR_DQS1") is True
    assert is_high_speed_net("SDIO_CMD") is True
    assert is_high_speed_net("VCC_3V3", board) is False
    assert is_high_speed_net("GND", board) is False
    assert is_high_speed_net("LED_CTRL", board) is False

    report = scan_board_return_paths(board)
    assert report.passed is False
    assert "MIPI_CLK_P" in report.scanned_nets
    assert "USB3_TX_N" in report.scanned_nets
    assert "LED_CTRL" not in report.scanned_nets

    # Stackup neighbor mapping: microstrip has 1 adjacent layer, stripline has 2
    assert report.reference_layer_map["TopLayer"] == ("Inner1_GND",)
    assert report.reference_layer_map["Inner1_GND"] == ("TopLayer", "Inner2_PWR")
    assert report.reference_layer_map["BottomLayer"] == ("Inner2_PWR",)

    kinds = {c.kind for c in report.crossings}
    assert ReturnPathIssueKind.SPLIT_CROSSING in kinds
    assert ReturnPathIssueKind.ANTIPAD_VOID in kinds
    assert ReturnPathIssueKind.LAYER_TRANSITION in kinds

    # Split-crossing stitching via must sit near split edge over copper, not void center (x=20)
    split_cr = next(c for c in report.crossings if c.kind == ReturnPathIssueKind.SPLIT_CROSSING)
    stitch_x = split_cr.suggested_stitching_via_mm[0]
    assert stitch_x < 18.0 or stitch_x > 22.0
    assert split_cr.stitching_net == "GND"

    # Crossings must be ranked by descending severity_score
    scores = [c.severity_score for c in report.crossings]
    assert scores == sorted(scores, reverse=True)

    # Adding a nearby GND stitching via resolves the LAYER_TRANSITION finding
    board.vias.append(
        Via(
            net="GND",
            x_mm=11.0,
            y_mm=5.0,
            drill_mm=0.25,
            pad_mm=0.5,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
    )
    report_fixed = scan_board_return_paths(board)
    assert report_fixed.layer_transitions == []


def test_trace_footprint_width_catches_grazing_split_overhang() -> None:
    """Trace centerline stays inside plane (x=17.95), but 0.4 mm width overhangs split at x=18.0."""
    board = BoardGeometry(
        name="grazing_check",
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35.0e-6),
            StackupLayer(name="Inner1_GND", index=2, kind="copper", thickness_m=35.0e-6),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)),
            )
        ],
        traces=[
            TraceSegment(
                net="PCIE_TX_P",
                layer="TopLayer",
                start_mm=(17.95, 2.0),
                end_mm=(17.95, 18.0),
                width_mm=0.4,
            )
        ],
    )
    report = scan_board_return_paths(board)
    assert report.passed is False
    assert len(report.crossings) == 1
    assert report.crossings[0].net == "PCIE_TX_P"


# ---------------------------------------------------------------------------
# 3. Free-space additive patch generator & Shapely collision blocking
# ---------------------------------------------------------------------------


def test_patch_generator_produces_all_four_kinds_snapped_to_mil_grid(enable_trace_widening) -> None:
    board = _make_4layer_board()
    # Give USB3_TX_N a second ground contact, separate from the power corridor.
    board.polygons = [
        p
        for p in board.polygons
        if p.layer != "Inner2_PWR"
    ] + [
        CopperPolygon(
            net="VCC_3V3",
            layer="Inner2_PWR",
            exterior_mm=((2.0, 20.0), (30.0, 20.0), (30.0, 28.0), (2.0, 28.0)),
        ),
        CopperPolygon(
            net="GND",
            layer="Inner2_PWR",
            exterior_mm=((5, 1), (15, 1), (15, 8), (5, 8)),
        ),
    ]
    rp_report = scan_board_return_paths(board)

    result = generate_additive_patches(
        board,
        ir_hotspots=[
            IrDropHotspot(
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=15.0,
                y_mm=24.0,
                current_density_a_per_mm2=42.5,
                ir_drop_mv=68.0,
            )
        ],
        thermal_hotspots=[
            ThermalHotspot(
                layer="TopLayer",
                x_mm=40.0,
                y_mm=22.0,
                temp_c=92.0,
                temp_rise_c=67.0,
                refdes="U1",
                net="GND",
            )
        ],
        overloaded_vias=[
            OverloadedViaSpec(
                net="VCC_3V3",
                x_mm=25.0,
                y_mm=24.0,
                start_layer="TopLayer",
                end_layer="Inner2_PWR",
                current_a=2.8,
                utilization_ratio=1.45,
            )
        ],
        return_path_crossings=rp_report.crossings,
        constraints=PatchConstraints(grid_snap_mil=1.0),
    )

    kinds = {p.kind for p in result.patches}
    assert kinds == {
        PatchKind.WIDEN_TRACE,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_STITCHING_VIA,
    }

    # Every generated patch must pass independent Shapely clearance verification & mil grid snap
    for patch in result.patches:
        ok, reason = verify_patch_clearance(board, patch)
        assert ok is True, f"Patch {patch.patch_id} failed clearance: {reason}"
        if "x_mm" in patch.params:
            x_val = float(patch.params["x_mm"])
            y_val = float(patch.params["y_mm"])
            assert math.isclose(x_val, snap_mm_to_mil_grid(x_val, 1.0), abs_tol=1e-6)
            assert math.isclose(y_val, snap_mm_to_mil_grid(y_val, 1.0), abs_tol=1e-6)


def test_patch_generator_blocks_keepout_and_foreign_copper_with_downgrade_advice(enable_trace_widening) -> None:
    board = _make_4layer_board()
    # Add a REGION keepout right over the VCC_3V3 trace AND a keepout over U1 thermal pad
    board.keepouts.extend(
        [
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((4.0, 23.0), (26.0, 23.0), (26.0, 25.0), (4.0, 25.0)),
                reason="mechanical_keepout",
            ),
            KeepoutRegion(
                layer="ALL",
                exterior_mm=((35.0, 17.0), (45.0, 17.0), (45.0, 27.0), (35.0, 27.0)),
                reason="antenna_keepout",
            ),
        ]
    )
    # Also surround the overloaded via at (25, 24) with foreign-net copper on TopLayer
    board.polygons.append(
        CopperPolygon(
            net="FOREIGN_SIG",
            layer="TopLayer",
            exterior_mm=((21.0, 20.0), (29.0, 20.0), (29.0, 28.0), (21.0, 28.0)),
        )
    )

    result = generate_additive_patches(
        board,
        ir_hotspots=[
            IrDropHotspot(
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=15.0,
                y_mm=24.0,
                current_density_a_per_mm2=50.0,
                ir_drop_mv=80.0,
            )
        ],
        thermal_hotspots=[
            ThermalHotspot(
                layer="TopLayer",
                x_mm=40.0,
                y_mm=22.0,
                temp_c=95.0,
                refdes="U1",
                net="GND",
            )
        ],
        overloaded_vias=[
            OverloadedViaSpec(
                net="VCC_3V3",
                x_mm=25.0,
                y_mm=24.0,
                start_layer="TopLayer",
                end_layer="Inner2_PWR",
                current_a=3.1,
                utilization_ratio=1.6,
            )
        ],
    )

    assert result.patches == []
    assert len(result.downgrade_advice) == 3
    reasons = {d.kind: d.blocking_reason for d in result.downgrade_advice}
    assert reasons[PatchKind.WIDEN_TRACE].startswith("keepout_region")
    assert reasons[PatchKind.ADD_THERMAL_VIA].startswith("keepout_region")
    assert (
        "keepout_region" in reasons[PatchKind.ADD_CURRENT_VIA]
        or "foreign_copper_clearance" in reasons[PatchKind.ADD_CURRENT_VIA]
    )


def test_inner_plane_antipad_protects_adjacent_high_speed_return_path() -> None:
    """A foreign-net via whose inner-plane antipad cuts under a high-speed trace is blocked."""
    board = _make_4layer_board()
    bad_via_patch = AdditivePatch(
        patch_id="p_bad_antipad",
        kind=PatchKind.ADD_CURRENT_VIA,
        net="VCC_3V3",
        layer="TopLayer->Inner2_PWR",
        params={
            "x_mm": 12.0,
            "y_mm": 10.2,
            "drill_mm": 0.3,
            "pad_mm": 0.6,
            "start_layer": "TopLayer",
            "end_layer": "Inner2_PWR",
        },
    )
    ok, reason = verify_patch_clearance(board, bad_via_patch)
    assert ok is False
    assert "foreign_copper_clearance" in reason or "inner_plane_antipad_return_path" in reason

    # Even if TopLayer trace is offset 0.5 mm away (clear on TopLayer), antipad on Inner1_GND
    # still touches MIPI_CLK_P footprint on TopLayer -> rejected by antipad return-path guard!
    antipad_only_patch = AdditivePatch(
        patch_id="p_antipad_only",
        kind=PatchKind.ADD_CURRENT_VIA,
        net="VCC_3V3",
        layer="Inner1_GND->Inner2_PWR",
        params={
            "x_mm": 12.0,
            "y_mm": 10.4,
            "drill_mm": 0.3,
            "pad_mm": 0.6,
            "start_layer": "Inner1_GND",
            "end_layer": "Inner2_PWR",
        },
    )
    ok2, reason2 = verify_patch_clearance(board, antipad_only_patch)
    assert ok2 is False
    assert reason2 == "inner_plane_antipad_return_path:Inner1_GND"


def test_patch_generator_strtree_scales_fast_on_dense_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """STRtree spatial index must keep patch generation sub-second on dense boards."""
    traces = [
        TraceSegment(
            net=f"SIG_{i % 60}",
            layer="TopLayer" if i % 2 == 0 else "BottomLayer",
            start_mm=(float(i % 100), float((i // 100) * 1.5)),
            end_mm=(float(i % 100) + 0.8, float((i // 100) * 1.5)),
            width_mm=0.15,
        )
        for i in range(4000)
    ]
    traces.append(
        TraceSegment(
            net="VCC_3V3",
            layer="TopLayer",
            start_mm=(120.0, 20.0),
            end_mm=(135.0, 20.0),
            width_mm=0.4,
        )
    )
    pads = [
        Pad(
            refdes=f"R{i}",
            pin="1",
            net=f"SIG_{i % 60}",
            layer="TopLayer",
            x_mm=float(i % 80),
            y_mm=float((i // 80) * 2.0),
            width_mm=0.6,
            height_mm=0.6,
        )
        for i in range(1000)
    ]
    vias = [
        Via(
            net=f"SIG_{i % 60}",
            x_mm=float(i % 50) * 1.8,
            y_mm=float((i // 50) * 2.0),
            drill_mm=0.25,
            pad_mm=0.5,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
        for i in range(500)
    ]
    board = BoardGeometry(
        name="dense_perf_board",
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35.0e-6),
            StackupLayer(name="Inner1_GND", index=2, kind="copper", thickness_m=17.5e-6),
            StackupLayer(name="Inner2_PWR", index=3, kind="copper", thickness_m=17.5e-6),
            StackupLayer(name="BottomLayer", index=4, kind="copper", thickness_m=35.0e-6),
        ],
        nets={
            "GND": NetInfo(name="GND", is_ground=True),
            "VCC_3V3": NetInfo(name="VCC_3V3", is_power=True),
        },
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (150.0, 0.0), (150.0, 80.0), (0.0, 80.0)),
            )
        ],
        traces=traces,
        pads=pads,
        vias=vias,
    )

    from eprjphys.patching import generator as patch_gen

    orig_strtree = patch_gen.STRtree
    strtree_builds = 0

    class _CountedSTRtree(orig_strtree):
        def __init__(self, *args, **kwargs):
            nonlocal strtree_builds
            strtree_builds += 1
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(patch_gen, "STRtree", _CountedSTRtree)
    res = generate_additive_patches(
        board,
        ir_hotspots=[
            IrDropHotspot(
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=125.0,
                y_mm=20.0,
                current_density_a_per_mm2=45.0,
            )
        ],
        thermal_hotspots=[
            ThermalHotspot(
                layer="TopLayer", x_mm=130.0, y_mm=50.0 + i * 2.5, temp_c=85.0, net="GND"
            )
            for i in range(10)
        ],
        overloaded_vias=[
            OverloadedViaSpec(
                net="VCC_3V3",
                x_mm=120.0 + i * 2.5,
                y_mm=35.0,
                start_layer="TopLayer",
                end_layer="Inner2_PWR",
                current_a=2.5,
                utilization_ratio=1.3,
            )
            for i in range(5)
        ],
    )
    assert strtree_builds > 0, "Expected generate_additive_patches to use STRtree spatial indexing"
    assert len(res.patches) >= 10


# ---------------------------------------------------------------------------
# 4. Interactive offline single-file HTML heatmap report
# ---------------------------------------------------------------------------


def test_interactive_html_report_is_fully_offline_and_renders_before_after(tmp_path: Path) -> None:
    ir_grid = np.array(
        [
            [5.0, 12.0, 20.0, np.nan],
            [8.0, 18.5, 42.0, 55.0],
            [10.0, 25.0, 61.5, 72.0],
        ],
        dtype=float,
    )
    j_grid = np.array(
        [
            [4.0, 9.0, 15.0, np.nan],
            [6.0, 14.0, 35.0, 48.0],
            [8.0, 19.0, 52.0, 60.0],
        ],
        dtype=float,
    )
    dt_grid = np.array(
        [
            [4.0, 8.0, 14.0, 18.0],
            [6.0, 15.0, 28.0, 35.0],
            [7.0, 20.0, 38.0, 46.0],
        ],
        dtype=float,
    )

    report_data = HtmlReportData(
        board_name="demo_4l_board",
        layers=[
            LayerFieldMap(
                layer="TopLayer",
                x_min_mm=0.0,
                x_max_mm=50.0,
                y_min_mm=0.0,
                y_max_mm=30.0,
                ir_drop_mv=ir_grid,
                current_density_a_per_mm2=j_grid,
                temp_rise_c=dt_grid,
            ),
            LayerFieldMap(
                layer="Inner1_GND",
                x_min_mm=0.0,
                x_max_mm=50.0,
                y_min_mm=0.0,
                y_max_mm=30.0,
                ir_drop_mv=ir_grid * 0.25,
                current_density_a_per_mm2=j_grid * 0.2,
                temp_rise_c=dt_grid * 0.85,
            ),
        ],
        hotspots=[
            HotspotEntry(
                rank=1,
                category="IR-Drop",
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=15.0,
                y_mm=24.0,
                value=72.0,
                unit="mV",
                note="Neckdown corridor near regulator output",
            )
        ],
        overloaded_vias=[
            ViaTableRow(
                net="VCC_3V3",
                x_mm=25.0,
                y_mm=24.0,
                start_layer="TopLayer",
                end_layer="Inner2_PWR",
                current_a=2.8,
                utilization_ratio=1.45,
                temp_rise_c=31.2,
                status="overloaded",
                recommendation="Add 1-2 parallel 0.3 mm vias",
            )
        ],
        return_path_overlays=[
            ReturnPathOverlay(
                net="MIPI_CLK_P",
                layer="TopLayer",
                ref_layer="Inner1_GND",
                kind="split_crossing",
                start_mm=(18.0, 10.0),
                end_mm=(22.0, 10.0),
                length_mm=4.0,
                suggested_stitching_via_mm=(17.6, 10.6),
                severity_score=5.2,
            )
        ],
        comparison=BeforeAfterComparison(
            before_max_ir_drop_mv=72.0,
            after_max_ir_drop_mv=41.5,
            before_peak_temp_c=88.4,
            after_peak_temp_c=74.1,
            before_peak_j_a_per_mm2=60.0,
            after_peak_j_a_per_mm2=34.0,
            before_return_crossings=2,
            after_return_crossings=0,
            patch_entries=[
                PatchStatusEntry(
                    patch_id="p_widen_01",
                    kind="widen_trace",
                    net="VCC_3V3",
                    layer="TopLayer",
                    status="applied",
                    new_drc_errors=0,
                    summary="Widened trace 0.50 -> 0.75 mm",
                ),
                PatchStatusEntry(
                    patch_id="p_tvia_01",
                    kind="add_thermal_via",
                    net="GND",
                    layer="TopLayer",
                    status="rolled_back",
                    new_drc_errors=1,
                    summary="Rolled back due to pad clearance DRC",
                ),
            ],
            downgrade_advice=[
                DowngradedRecommendation(
                    candidate_id="cvia_01",
                    kind=PatchKind.ADD_CURRENT_VIA,
                    net="VCC_3V3",
                    layer="TopLayer->Inner2_PWR",
                    x_mm=25.0,
                    y_mm=24.0,
                    blocking_reason="keepout_region:TopLayer",
                    advice="Use 2 oz copper or move transition away from keepout.",
                )
            ],
        ),
    )

    out_html = tmp_path / "interactive_report.html"
    html_text = render_interactive_html_report(report_data, out_path=out_html)
    assert out_html.is_file()

    # STRICT offline requirement: zero http:// or https:// CDN/external links!
    assert "http://" not in html_text.lower()
    assert "https://" not in html_text.lower()

    # Interactive elements, tables, Before/After panel, Y-up origin, and disclaimer
    assert 'id="heatmap-canvas"' in html_text
    assert 'id="layer-tabs"' in html_text
    assert 'id="mode-tabs"' in html_text
    assert 'id="before-after-panel"' in html_text
    assert "优化前后对比" in html_text
    assert "72.00 &rarr; 41.50 mV" in html_text
    assert "88.40 &deg;C &rarr; 74.10 &deg;C" in html_text
    assert "p_widen_01" in html_text
    assert "p_tvia_01" in html_text
    assert "已回滚" in html_text
    assert "命中禁止布线/禁止打孔区域" in html_text
    assert "建模边界与适用范围声明" in html_text
    assert NON_CERTIFICATION_DISCLAIMER_ZH in html_text
    assert "not replace 3d full-wave em" not in html_text.lower()
    assert "-14.30 °C" in html_text
    assert "-26.00 A/mm²" in html_text

    # Embedded JSON payload must parse cleanly with NaN converted to null
    match = re.search(
        r'<script id="eprjphys-data" type="application/json">(.*?)</script>',
        html_text,
        flags=re.S,
    )
    assert match is not None
    embedded = json.loads(match.group(1))
    assert embedded["origin"] == "lower"
    assert len(embedded["layers"]) == 2
    assert embedded["layers"][0]["fields"]["ir_drop_mv"][0][3] is None
    assert embedded["crossings"][0]["kind"] == "split_crossing"
    assert embedded["crossings"][0]["kind_label"] == RETURN_PATH_KIND_LABELS["split_crossing"]


def test_interactive_html_report_localizes_copy_enums_and_units() -> None:
    """HTML report localizes disclaimer, table enums, canvas labels, and KPI units."""
    data = HtmlReportData(
        board_name="zh_localization_board",
        layers=[
            LayerFieldMap(
                layer="TopLayer",
                x_min_mm=0.0,
                x_max_mm=50.0,
                y_min_mm=0.0,
                y_max_mm=40.0,
                ir_drop_mv=np.array([[5.0, 12.0], [18.0, 32.0]], dtype=float),
            )
        ],
        hotspots=[
            HotspotEntry(1, "IR-Drop", "VCC_3V3", "TopLayer", 10.0, 12.0, 32.0, "mV"),
            HotspotEntry(2, "Current Density", "VCC_3V3", "TopLayer", 15.0, 16.0, 44.0, "A/mm²"),
            HotspotEntry(3, "Thermal", "VCC_3V3", "TopLayer", 20.0, 18.0, 28.0, "°C"),
            HotspotEntry(4, "Return-Path", "USB_DP", "TopLayer", 25.0, 20.0, 4.0, "mm"),
            HotspotEntry(5, "custom_raw_cat", "NET_X", "TopLayer", 30.0, 22.0, 1.0, "mV"),
        ],
        device_junctions=[
            DeviceJunctionTableRow(
                refdes="U1",
                layer="TopLayer",
                power_w=1.2,
                board_temp_c=60.0,
                junction_temp_c=88.0,
                tj_max_c=125.0,
                margin_c=37.0,
                model_kind="2r",
            ),
            DeviceJunctionTableRow(
                refdes="U2",
                layer="TopLayer",
                power_w=0.5,
                board_temp_c=52.0,
                junction_temp_c=None,
                model_kind="surface",
            ),
            DeviceJunctionTableRow(
                refdes="U3",
                layer="TopLayer",
                power_w=0.8,
                board_temp_c=58.0,
                junction_temp_c=80.0,
                tj_max_c=125.0,
                margin_c=45.0,
                model_kind="2r_jedec",
            ),
            DeviceJunctionTableRow(
                refdes="U4",
                layer="TopLayer",
                power_w=0.4,
                board_temp_c=49.0,
                junction_temp_c=None,
                model_kind="unknown_model_kind",
            ),
        ],
        overloaded_vias=[
            ViaTableRow(
                "VCC_3V3", 10.0, 10.0, "TopLayer", "BottomLayer", 2.0, 1.25, 18.0, "overloaded"
            ),
            ViaTableRow(
                "VCC_3V3", 12.0, 10.0, "TopLayer", "BottomLayer", 1.3, 0.85, 11.0, "warning"
            ),
            ViaTableRow("GND", 14.0, 10.0, "TopLayer", "BottomLayer", 0.5, 0.35, 3.0, "ok"),
            ViaTableRow(
                "NET_U", 16.0, 10.0, "TopLayer", "BottomLayer", 0.4, 0.25, 2.0, "unknown_via_st"
            ),
        ],
        return_path_overlays=[
            ReturnPathOverlay(
                net="USB_DP",
                layer="TopLayer",
                ref_layer="Inner1_GND",
                kind="antipad_void",
                start_mm=(10.0, 10.0),
                end_mm=(14.0, 10.0),
                length_mm=4.0,
                suggested_stitching_via_mm=(12.0, 11.0),
            ),
            ReturnPathOverlay(
                net="CLK_P",
                layer="TopLayer",
                ref_layer="Inner1_GND",
                kind="layer_transition",
                start_mm=(20.0, 20.0),
                end_mm=(20.0, 20.0),
                length_mm=0.0,
                suggested_stitching_via_mm=(21.0, 20.0),
            ),
            ReturnPathOverlay(
                net="HDMI_P",
                layer="TopLayer",
                ref_layer="Inner1_GND",
                kind="split_crossing",
                start_mm=(30.0, 15.0),
                end_mm=(34.0, 15.0),
                length_mm=4.0,
                suggested_stitching_via_mm=(32.0, 16.0),
            ),
            ReturnPathOverlay(
                net="MISC_SIG",
                layer="TopLayer",
                ref_layer="Inner1_GND",
                kind="custom_return_kind",
                start_mm=(35.0, 15.0),
                end_mm=(37.0, 15.0),
                length_mm=2.0,
                suggested_stitching_via_mm=None,
            ),
        ],
        comparison=BeforeAfterComparison(
            before_max_ir_drop_mv=60.0,
            after_max_ir_drop_mv=35.0,
            before_peak_temp_c=85.0,
            after_peak_temp_c=72.5,
            before_peak_j_a_per_mm2=52.0,
            after_peak_j_a_per_mm2=30.0,
            before_return_crossings=3,
            after_return_crossings=1,
            patch_entries=[
                PatchStatusEntry("p1", "add_current_via", "VCC_3V3", "TopLayer", "applied"),
                PatchStatusEntry("p2", "add_thermal_via", "GND", "TopLayer", "rolled_back"),
                PatchStatusEntry("p3", "add_stitching_via", "GND", "TopLayer", "validation_failed"),
                PatchStatusEntry("p4", "widen_trace", "VCC_3V3", "TopLayer", "dry_run"),
                PatchStatusEntry("p5", "shove_trace", "VCC_3V3", "TopLayer", "cli_error"),
                PatchStatusEntry(
                    "p6", "unknown_patch_kind", "NET_X", "TopLayer", "unknown_patch_status"
                ),
            ],
            downgrade_advice=[
                DowngradedRecommendation(
                    candidate_id="d1",
                    kind=PatchKind.ADD_CURRENT_VIA,
                    net="VCC_3V3",
                    layer="TopLayer->Inner2_PWR",
                    x_mm=10.0,
                    y_mm=12.0,
                    blocking_reason="keepout_region:TopLayer",
                    advice="请手动避开禁布区。",
                ),
                DowngradedRecommendation(
                    candidate_id="d2",
                    kind=PatchKind.WIDEN_TRACE,
                    net="VCC_3V3",
                    layer="TopLayer",
                    x_mm=15.0,
                    y_mm=14.0,
                    blocking_reason="unknown_blocking_token",
                    advice="请结合周边走线手动调整。",
                ),
            ],
        ),
    )

    doc = render_interactive_html_report(data)
    visible_html = doc.split('<script id="eprjphys-data"', 1)[0]

    # 1. Default disclaimer uses Chinese copy from NON_CERTIFICATION_DISCLAIMER_ZH
    assert NON_CERTIFICATION_DISCLAIMER_ZH in DEFAULT_MODELING_DISCLAIMER
    disclaimer_sec = re.search(
        r'<section class="panel" id="modeling-boundary-disclaimer">(.*?)</section>',
        visible_html,
        flags=re.S,
    )
    assert disclaimer_sec is not None
    assert NON_CERTIFICATION_DISCLAIMER_ZH in disclaimer_sec.group(1)
    assert "Modeling Scope" not in disclaimer_sec.group(1)

    # 2. Localized labels appear in visible tables and advice
    for expected in (
        "并联载流过孔",
        "散热过孔",
        "地回流缝合孔",
        "加宽走线",
        "偏心让位加宽",
        "版图优化补丁",
        "已应用",
        "已回滚",
        "校验失败",
        "预演模式",
        "执行出错",
        "未知状态",
        "命中禁止布线/禁止打孔区域",
        "周围空间或安全间距受限",
        "直流压降",
        "电流密度",
        "温升热点",
        "回流路径",
        "其他热点",
        "双热阻（2R）",
        "双热阻（JEDEC 2R）",
        "板面近似",
        "其他热模型",
        "过载",
        "警告",
        "正常",
    ):
        assert expected in visible_html, f"Missing localized label: {expected}"

    # 3. Raw snake_case / English enum tokens do not leak into visible HTML
    for leaked in (
        "add_current_via",
        "add_thermal_via",
        "add_stitching_via",
        "widen_trace",
        "shove_trace",
        "unknown_patch_kind",
        "rolled_back",
        "validation_failed",
        "dry_run",
        "cli_error",
        "unknown_patch_status",
        "keepout_region:TopLayer",
        "unknown_blocking_token",
        "custom_raw_cat",
        "2r_jedec",
        "unknown_model_kind",
        "unknown_via_st",
        ">overloaded<",
        ">warning<",
        ">IR-Drop<",
        ">Current Density<",
        ">Thermal<",
        ">Return-Path<",
        ">surface<",
        ">2r<",
    ):
        assert leaked not in visible_html, f"Raw token leaked into visible HTML: {leaked}"

    # 4. Comparison KPI delta badges use matching °C and A/mm² units
    assert "-12.50 °C (-14.7%)" in visible_html
    assert "-22.00 A/mm² (-42.3%)" in visible_html
    assert "A/mm2" not in visible_html

    # 5. Embedded JSON preserves raw enum keys while adding localized kind_label
    match = re.search(
        r'<script id="eprjphys-data" type="application/json">(.*?)</script>',
        doc,
        flags=re.S,
    )
    assert match is not None
    embedded = json.loads(match.group(1))
    by_kind = {c["kind"]: c["kind_label"] for c in embedded["crossings"]}
    assert by_kind == {
        "antipad_void": RETURN_PATH_KIND_LABELS["antipad_void"],
        "layer_transition": RETURN_PATH_KIND_LABELS["layer_transition"],
        "split_crossing": RETURN_PATH_KIND_LABELS["split_crossing"],
        "custom_return_kind": "回流路径不连续",
    }
    assert {h["category"] for h in embedded["hotspots"]} == {
        "IR-Drop",
        "Current Density",
        "Thermal",
        "Return-Path",
        "custom_raw_cat",
    }


def test_thermal_via_never_escapes_board_outline_or_floats_off_copper() -> None:
    """Regression: thermal vias near board edges must never drift outside the outline or onto bare FR4."""
    from eprjphys.core.ir import BoardOutline
    from eprjphys.report.summary import describe_downgraded
    from eprjphys.solvers.thermal_25d import _extract_thermal_hotspots

    stackup = [
        StackupLayer(name="Top Layer", index=1, kind="copper", thickness_m=35.0e-6),
        StackupLayer(name="Dielectric", index=2, kind="dielectric", thickness_m=1.5e-3, material="FR4"),
        StackupLayer(name="Bottom Layer", index=3, kind="copper", thickness_m=35.0e-6),
    ]
    outline = BoardOutline(
        exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0), (0.0, 0.0)),
        cutouts_mm=(((28.0, 6.0), (34.0, 6.0), (34.0, 12.0), (28.0, 12.0), (28.0, 6.0)),),
    )

    # 1) Poured foreign GND plane on Bottom Layer under an LDO +3V3 tab near y=0:
    #    previously candidates stepped past y=0 into empty space outside the board.
    board_blocked = BoardGeometry(
        name="edge_ldo_blocked",
        stackup=stackup,
        outline=outline,
        nets={
            "+3V3": NetInfo(name="+3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        pads=[
            Pad("U4", "2", "+3V3", "Top Layer", 14.05, 3.22, 1.90, 5.38),
            Pad("U4", "1", "GND", "Top Layer", 15.56, 5.93, 0.67, 1.58),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Bottom Layer",
                exterior_mm=((0.4, 0.4), (39.6, 0.4), (39.6, 19.6), (0.4, 19.6), (0.4, 0.4)),
            )
        ],
    )
    hotspots = [
        ThermalHotspot(layer="Top Layer", x_mm=14.05, y_mm=1.2, temp_c=88.0, temp_rise_c=63.0, net="+3V3"),
        ThermalHotspot(layer="Top Layer", x_mm=13.0, y_mm=1.0, temp_c=82.0, temp_rise_c=57.0, net="+3V3"),
        ThermalHotspot(layer="Top Layer", x_mm=15.0, y_mm=1.0, temp_c=79.0, temp_rise_c=54.0, net="+3V3"),
    ]
    res_blocked = generate_additive_patches(board_blocked, thermal_hotspots=hotspots)
    assert res_blocked.patches == []
    assert len(res_blocked.downgrade_advice) == 3

    # Independent clearance verification must reject out-of-board, edge-grazing, and cutout vias,
    # even when edge_clearance_mm == 0.0.
    for x_bad, y_bad in [(14.0, -0.2), (14.0, 0.2), (31.0, 9.0)]:
        bad_patch = AdditivePatch(
            patch_id="p_bad_edge",
            kind=PatchKind.ADD_THERMAL_VIA,
            net="+3V3",
            layer="Top Layer",
            params={
                "x_mm": x_bad,
                "y_mm": y_bad,
                "drill_mm": 0.3,
                "pad_mm": 0.6,
                "start_layer": "Top Layer",
                "end_layer": "Bottom Layer",
            },
        )
        ok, reason = verify_patch_clearance(board_blocked, bad_patch)
        assert ok is False and reason == "board_edge_clearance"
    ok_zero_edge, reason_zero_edge = verify_patch_clearance(
        board_blocked,
        AdditivePatch(
            patch_id="p_out_zero_clr",
            kind=PatchKind.ADD_THERMAL_VIA,
            net="+3V3",
            layer="Top Layer",
            params={
                "x_mm": 14.0,
                "y_mm": -0.5,
                "drill_mm": 0.3,
                "pad_mm": 0.6,
                "start_layer": "Top Layer",
                "end_layer": "Bottom Layer",
            },
        ),
        constraints=PatchConstraints(board_edge_clearance_mm=0.0),
    )
    assert ok_zero_edge is False and reason_zero_edge == "board_edge_clearance"

    # 2) Unpoured bottom layer: thermal vias must ONLY land on real +3V3 copper on Top Layer,
    #    never floating on bare FR4 outside the +3V3 pad (x in [13.10, 15.00], y in [0.53, 5.91]).
    board_open = BoardGeometry(
        name="edge_ldo_open",
        stackup=stackup,
        outline=outline,
        nets={
            "+3V3": NetInfo(name="+3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        pads=[
            Pad("U4", "2", "+3V3", "Top Layer", 14.05, 3.22, 1.90, 5.38),
        ],
    )
    res_open = generate_additive_patches(
        board_open,
        thermal_hotspots=[
            ThermalHotspot(layer="Top Layer", x_mm=14.05, y_mm=2.5, temp_c=88.0, temp_rise_c=63.0, net="+3V3"),
            # Far from +3V3 copper (in bare FR4): must NOT produce a floating orphan via
            ThermalHotspot(layer="Top Layer", x_mm=8.0, y_mm=8.0, temp_c=70.0, temp_rise_c=45.0, net="+3V3"),
        ],
    )
    assert len(res_open.patches) == 1
    p0 = res_open.patches[0]
    assert 13.10 <= float(p0.params["x_mm"]) <= 15.00
    assert 0.55 <= float(p0.params["y_mm"]) <= 5.91
    assert p0.params["dual_layer_copper"] is False
    assert len(res_open.downgrade_advice) == 1
    assert res_open.downgrade_advice[0].blocking_reason == "no_same_net_copper"

    # 3) Overloaded current via near the board edge must also respect board outline & edge clearance.
    res_cvia = generate_additive_patches(
        board_open,
        overloaded_vias=[
            OverloadedViaSpec(
                net="+3V3",
                x_mm=14.0,
                y_mm=0.6,
                start_layer="Top Layer",
                end_layer="Bottom Layer",
                current_a=2.5,
                utilization_ratio=1.5,
            )
        ],
    )
    for p in res_cvia.patches:
        ok, reason = verify_patch_clearance(board_open, p)
        assert ok is True, reason
        assert float(p.params["y_mm"]) >= 0.25 + float(p.params["pad_mm"]) / 2.0 - 1e-6

    # 4) Thermal hotspot extraction must ignore cells outside board_area_fraction > 0.
    temp_grid = np.array([[[99.0, 50.0], [45.0, 40.0]]], dtype=float)
    power_grid = np.zeros_like(temp_grid)
    area_frac = np.array([[0.0, 1.0], [1.0, 1.0]], dtype=float)
    extracted = _extract_thermal_hotspots(
        layer_names=("Top Layer",),
        x_coords_mm=np.array([1.0, 5.0]),
        y_coords_mm=np.array([1.0, 5.0]),
        dx_mm=4.0,
        dy_mm=4.0,
        temperature_c=temp_grid,
        ambient_temp_c=25.0,
        power_map_w=power_grid,
        top_n=4,
        min_separation_mm=1.0,
        board_area_fraction=area_frac,
    )
    assert len(extracted) == 3
    assert all((h.x_mm, h.y_mm) != (1.0, 1.0) for h in extracted)

    # 5) Blocking reasons map to clear Chinese explanations for downgraded advice.
    for reason_code in ("board_edge_clearance", "no_same_net_copper"):
        desc = describe_downgraded(
            kind="add_thermal_via",
            net="+3V3",
            layer="Top Layer",
            x_mm=14.05,
            y_mm=1.2,
            blocking_reason=reason_code,
        )
        assert reason_code not in desc["blocking_reason_label"]
        assert len(desc["blocking_reason_label"]) >= 4


class _StatefulDiskBackedClient:
    """Simulates real lceda-pro session memory loaded from disk on `open_session`."""

    def __init__(
        self,
        epcb2_path: Path,
        *,
        repour_count: int = 1,
        clobber_on_save_bytes: bytes | None = None,
        fail_close: bool = False,
    ) -> None:
        self._epcb2_path = epcb2_path
        self._repour_count = repour_count
        self._clobber_on_save_bytes = clobber_on_save_bytes
        self._fail_close = fail_close
        self._sessions: dict[str, bytes] = {}
        self.events: list[tuple[str, Any]] = []
        self.save_calls = 0

    def open_session(self, project_path: Any, *, headless: bool = True) -> str:
        sid = f"stateful-sess-{len(self.events) + 1}"
        # Real editor loads the current disk bytes into session memory on open.
        self._sessions[sid] = self._epcb2_path.read_bytes()
        self.events.append(("open_session", sid))
        return sid

    def close_session(self, sid: str, *, destroy: bool = True) -> bool:
        self.events.append(("close_session", sid))
        if self._fail_close:
            raise LcedaCliError("close_session failed")
        self._sessions.pop(sid, None)
        return True

    def abort_session(self, sid: str) -> bool:
        self.events.append(("abort_session", sid))
        if self._fail_close:
            raise LcedaCliError("abort_session failed")
        self._sessions.pop(sid, None)
        return True

    def invoke(
        self,
        sid: str,
        method: str,
        *,
        args: Any = None,
        code: str | None = None,
    ) -> Any:
        self.events.append(("invoke", (sid, method)))
        return type("Resp", (), {"ok": True, "value": True})()

    def validate_format(self, path: Path) -> Any:
        self.events.append(("validate_format", path.name))
        return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    def rebuild_copper_pours(self, sid: str) -> int:
        self.events.append(("repour", sid))
        if self._repour_count > 0:
            self._sessions[sid] = self._sessions[sid] + b'{"type":"POUR_REBUILT"}||{}|\n'
        return self._repour_count

    def run_detailed_drc(self, sid: str) -> DrcReport:
        self.events.append(("drc", sid))
        doc = self._sessions[sid]
        if b"SHORT_CIRCUIT" in doc:
            return DrcReport(
                passed=False,
                issues=[
                    DrcIssue(
                        rule="ShortCircuit",
                        severity="error",
                        message="Short circuit detected in loaded session document",
                        x_mm=10.0,
                        y_mm=10.0,
                        layer="1",
                    )
                ],
            )
        return DrcReport(passed=True, issues=[])

    def save_document(self, sid: str) -> bool:
        self.save_calls += 1
        self.events.append(("save_document", sid))
        if self._clobber_on_save_bytes is not None:
            self._epcb2_path.write_bytes(self._clobber_on_save_bytes)
        else:
            self._epcb2_path.write_bytes(self._sessions[sid])
        return True


def test_patch_writer_rejects_externally_injected_session(tmp_path: Path) -> None:
    epcb2 = tmp_path / "external_sess.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"ext-u1","ver":"1.0"}|\n'
    epcb2.write_bytes(original_bytes)
    orig_sha = compute_sha256(original_bytes)

    patch = AdditivePatch(
        patch_id="p_ext_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 5.0, "y_mm": 5.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    client = _StatefulDiskBackedClient(epcb2)
    writer_called = {"flag": False}

    def writer(path: Path, _: AdditivePatch) -> None:
        writer_called["flag"] = True
        path.write_bytes(original_bytes + b'{"type":"VIA","id":"v1"}||{}|\n')

    adapter = LcedaCliAdapter(
        client,
        project_path=epcb2,
        epcb2_path=epcb2,
        session_id="external-desktop-session",
    )
    res = adapter.apply_patch_transactionally(patch, patch_writer=writer)
    assert res.status == "validation_failed"
    assert res.validation_ok is False
    assert res.rollback_verified is False
    assert "externally injected session_id" in res.message
    assert writer_called["flag"] is False
    assert client.events == []
    assert compute_sha256(epcb2.read_bytes()) == orig_sha


def test_patch_writer_reloads_owned_session_catches_short_and_preserves_valid_edits(
    tmp_path: Path,
) -> None:
    # 1. Repro case: 67-byte .epcb2 patched to 101-byte short-circuiting file.
    # Reloaded session MUST detect the short, close dirty session, and restore original hash.
    epcb2 = tmp_path / "repro_short.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"repro-pcb-uuid-001"}|\n'
    assert len(original_bytes) == 67
    epcb2.write_bytes(original_bytes)
    orig_sha = compute_sha256(original_bytes)

    patch = AdditivePatch(
        patch_id="p_short_01",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Remove shorting via.",
    )

    def short_writer(path: Path, _: AdditivePatch) -> None:
        # 34 bytes added -> 101 bytes total, containing a short-circuit marker.
        path.write_bytes(original_bytes + b'{"type":"VIA","id":"SHORT_CIRCUIT"}\n')

    client_short = _StatefulDiskBackedClient(epcb2, repour_count=1)
    adapter_short = LcedaCliAdapter(client_short, project_path=epcb2, epcb2_path=epcb2)
    res_short = adapter_short.apply_patch_transactionally(patch, patch_writer=short_writer)
    assert res_short.status == "rolled_back"
    assert res_short.rollback_verified is True
    assert len(res_short.new_drc_issues) == 1
    assert res_short.new_drc_issues[0].rule == "ShortCircuit"
    assert client_short.save_calls == 0
    assert adapter_short.session_id is not None
    assert compute_sha256(epcb2.read_bytes()) == orig_sha
    # Verify close -> reload -> activate -> repour -> drc -> close -> rebuild clean session ordering.
    event_names = [e[0] for e in client_short.events]
    assert event_names.count("open_session") == 3
    assert event_names.count("close_session") == 2
    assert event_names[-1] == "drc"

    # 2. Valid patch with auto_repour=False -> save_document skipped, full patch preserved.
    valid_suffix = b'{"type":"VIA","id":"v_clean_01"}||{}|\n'

    def valid_writer(path: Path, _: AdditivePatch) -> None:
        path.write_bytes(path.read_bytes() + valid_suffix)

    client_no_repour = _StatefulDiskBackedClient(epcb2, repour_count=0)
    adapter_no_repour = LcedaCliAdapter(
        client_no_repour,
        project_path=epcb2,
        epcb2_path=epcb2,
        auto_repour=False,
    )
    res_no_repour = adapter_no_repour.apply_patch_transactionally(patch, patch_writer=valid_writer)
    assert res_no_repour.status == "applied"
    assert res_no_repour.repour_count == 0
    assert client_no_repour.save_calls == 0
    assert epcb2.read_bytes() == original_bytes + valid_suffix
    adapter_no_repour.close()

    # 3. Valid patch with auto_repour=True and repour_count > 0 -> save_document + post-save validate.
    epcb2.write_bytes(original_bytes)
    client_repour = _StatefulDiskBackedClient(epcb2, repour_count=2)
    adapter_repour = LcedaCliAdapter(
        client_repour,
        project_path=epcb2,
        epcb2_path=epcb2,
        auto_repour=True,
    )
    res_repour = adapter_repour.apply_patch_transactionally(patch, patch_writer=valid_writer)
    assert res_repour.status == "applied"
    assert res_repour.repour_count == 2
    assert client_repour.save_calls == 1
    assert valid_suffix in epcb2.read_bytes()
    assert b"POUR_REBUILT" in epcb2.read_bytes()
    assert [e[0] for e in client_repour.events].count("validate_format") == 2
    adapter_repour.close()

    # 4. Stale save_document clobbering disk back to pre-patch bytes -> caught & rolled back.
    epcb2.write_bytes(original_bytes)
    client_clobber = _StatefulDiskBackedClient(
        epcb2,
        repour_count=1,
        clobber_on_save_bytes=original_bytes,
    )
    adapter_clobber = LcedaCliAdapter(
        client_clobber,
        project_path=epcb2,
        epcb2_path=epcb2,
        auto_repour=True,
    )
    res_clobber = adapter_clobber.apply_patch_transactionally(patch, patch_writer=valid_writer)
    assert res_clobber.status == "rolled_back"
    assert res_clobber.rollback_verified is True
    assert "reverted to pre-patch snapshot" in res_clobber.message
    assert adapter_clobber.session_id is not None
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # 5. Stale save clobber when session close/abort also fails -> marked uncertain.
    epcb2.write_bytes(original_bytes)
    client_uncertain = _StatefulDiskBackedClient(
        epcb2,
        repour_count=1,
        clobber_on_save_bytes=original_bytes,
        fail_close=False,
    )

    def _fail_close_after_save(sid: str, *, destroy: bool = True) -> bool:
        client_uncertain.events.append(("close_session", sid))
        if client_uncertain.save_calls > 0:
            raise LcedaCliError("close_session failed after clobber")
        client_uncertain._sessions.pop(sid, None)
        return True

    def _fail_abort_after_save(sid: str) -> bool:
        client_uncertain.events.append(("abort_session", sid))
        raise LcedaCliError("abort_session failed after clobber")

    client_uncertain.close_session = _fail_close_after_save  # type: ignore[method-assign]
    client_uncertain.abort_session = _fail_abort_after_save  # type: ignore[method-assign]
    adapter_uncertain = LcedaCliAdapter(
        client_uncertain,
        project_path=epcb2,
        epcb2_path=epcb2,
        auto_repour=True,
    )
    res_uncertain = adapter_uncertain.apply_patch_transactionally(patch, patch_writer=valid_writer)
    assert res_uncertain.status == "uncertain"
    assert res_uncertain.rollback_verified is False
    assert adapter_uncertain.session_id is None


def test_patch_writer_multi_patch_rollback_clears_session_state_for_next_patch(
    tmp_path: Path,
) -> None:
    from eprjphys.orchestration.patch_apply import apply_patches_transactionally

    epcb2 = tmp_path / "multi_patch.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"multi-u1"}|\n'
    epcb2.write_bytes(original_bytes)

    patch_bad = AdditivePatch(
        patch_id="p_multi_1_bad",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
        fallback_advice="Skip bad via.",
    )
    patch_good = AdditivePatch(
        patch_id="p_multi_2_good",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 20.0, "y_mm": 20.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    def multi_writer(path: Path, p: AdditivePatch) -> None:
        if p.patch_id == "p_multi_1_bad":
            path.write_bytes(path.read_bytes() + b'{"type":"VIA","id":"SHORT_CIRCUIT"}\n')
        else:
            path.write_bytes(path.read_bytes() + b'{"type":"VIA","id":"v_good_02"}||{}|\n')

    client = _StatefulDiskBackedClient(epcb2, repour_count=0)
    adapter = LcedaCliAdapter(client, project_path=epcb2, epcb2_path=epcb2, auto_repour=False)
    summary = apply_patches_transactionally(
        epcb2,
        [patch_bad, patch_good],
        apply=True,
        adapter=adapter,
        patch_writer=multi_writer,
    )
    assert summary["apply_status"] == "partial_applied"
    assert summary["rolled_back_count"] == 1
    assert summary["applied_count"] == 1
    assert summary["failed_count"] == 0
    final_bytes = epcb2.read_bytes()
    assert b"SHORT_CIRCUIT" not in final_bytes
    assert b"v_good_02" in final_bytes
    assert adapter.session_id is None


def test_apply_patch_timeout_fences_adapter_without_blind_undo(tmp_path: Path) -> None:
    epcb2 = tmp_path / "single_timeout.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"single-to-1"}|\n'
    epcb2.write_bytes(original_bytes)
    orig_sha = compute_sha256(original_bytes)

    p1 = AdditivePatch(
        patch_id="p_to_1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 10.0, "y_mm": 10.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )
    p2 = AdditivePatch(
        patch_id="p_to_2",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={"x_mm": 15.0, "y_mm": 15.0, "drill_mm": 0.25, "pad_mm": 0.5},
    )

    class _TimeoutInvokeClient:
        def __init__(self) -> None:
            self.invoked: list[str] = []

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            if method.startswith("patch:"):
                epcb2.write_bytes(original_bytes + b'{"type":"VIA","id":"partial"}|\n')
                raise LcedaCliTimeoutError("RPC timed out mid-flight")
            return type("Resp", (), {"ok": True, "value": True})()

        def rebuild_copper_pours(self, sid: str) -> int:
            return 0

        def save_document(self, sid: str) -> bool:
            return True

        def validate_format(self, path: Path) -> Any:
            return type("Val", (), {"ok": True, "error_count": 0, "problems": []})()

    client = _TimeoutInvokeClient()
    adapter = LcedaCliAdapter(client, epcb2_path=epcb2, session_id="live-timeout-1")

    with pytest.raises(LcedaCliTimeoutError, match="timed out"):
        adapter.apply_patch(p1)

    # Must NOT run blind global undo on an unconfirmed mid-flight write
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] not in client.invoked
    assert adapter._uncertain is True
    assert p1.patch_id not in adapter._snapshots
    assert compute_sha256(epcb2.read_bytes()) == orig_sha

    # Subsequent writes are fenced and never invoke the client
    calls_before = len(client.invoked)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.apply_patch(p2)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.rollback_patch(p2)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.apply_batch_patches_with_prune([p2])
    assert adapter.apply_patch_transactionally(p2).status == "uncertain"
    assert len(client.invoked) == calls_before


def test_apply_patch_pre_dispatch_failure_does_not_fence_adapter(tmp_path: Path) -> None:
    epcb2 = tmp_path / "single_pre_fail.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"single-pre-1"}|\n'
    epcb2.write_bytes(original_bytes)

    bad_patch = AdditivePatch(
        patch_id="p_pre_bad",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={},  # Missing x_mm/y_mm -> fails in _build_patch_invoke_script before invoke
    )

    class _PreFailClient:
        def __init__(self) -> None:
            self.invoked: list[str] = []

        def invoke(
            self,
            sid: str,
            method: str,
            *,
            args: Any = None,
            code: str | None = None,
        ) -> Any:
            self.invoked.append(method)
            return type("Resp", (), {"ok": True, "value": True})()

    client = _PreFailClient()
    adapter = LcedaCliAdapter(client, epcb2_path=epcb2, session_id="live-pre-1")

    with pytest.raises(KeyError):
        adapter.apply_patch(bad_patch)

    assert adapter._uncertain is False
    assert client.invoked == []
    assert bad_patch.patch_id not in adapter._snapshots