from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from eprjphys.core.engineering_values import parse_engineering_value
from eprjphys.core.gate_findings import (
    EXIT_BLOCKING,
    EXIT_NOT_RUNNABLE,
    EXIT_OK,
    GateFinding,
    GateReport,
    exit_code,
    not_runnable_report,
    promote_strict,
)
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    Component,
    Model3DBinding,
    Pad,
    SilkscreenText,
    Via,
)
from eprjphys.core.payload import dumps_canonical
from eprjphys.core.schematic_ir import (
    Component3DAnchor,
    Mesh3DSnapshot,
    SchematicLayoutSnapshot,
    SheetPinTip,
    sheet_to_mm,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10k", 1e4),
        ("330R", 330.0),
        ("100nF", 1e-7),
        ("4.7uF", 4.7e-6),
        ("1MΩ", 1e6),
        ("4k7", 4700.0),
        ("1k5", 1500.0),
        ("2R2", 2.2),
        ("4n7", 4.7e-9),
        ("10mH", 1e-2),
        ("100mΩ", 0.1),
        ("1M", 1e6),
        ("22µF", 22e-6),
        ("22μF", 22e-6),
        ("47 pF", 47e-12),
        ("0.1", 0.1),
        ("1G", 1e9),
        ("10K", 1e4),
        ("4.7 kohm", 4700.0),
        (3.3, 3.3),
    ],
)
def test_parse_engineering_value(raw, expected):
    value = parse_engineering_value(raw)
    assert value is not None
    assert math.isclose(value, expected, rel_tol=1e-12)


@pytest.mark.parametrize("raw", ["", None, "abc", "10k5k", "STM32F103", "-5V", True, "1.2.3"])
def test_parse_engineering_value_rejects(raw):
    assert parse_engineering_value(raw) is None


def test_ir_defaults_are_backward_compatible():
    pad = Pad("R1", "1", "N1", "TopLayer", 0.0, 0.0, 1.0, 1.0)
    assert pad.solder_mask_expansion_mm is None
    assert pad.paste_mask_expansion_mm is None
    via = Via("N1", 0.0, 0.0, 0.3, 0.6, "TopLayer", "BottomLayer")
    assert via.solder_mask_expansion_mm is None
    comp = Component("R1", "c1", "TopLayer", 0.0, 0.0)
    assert comp.model_3d is None
    rules = BoardDesignRules()
    assert rules.to_compact_dict() == {"source": "board"}
    board = BoardGeometry(name="b")
    assert board.silkscreen_texts == []
    # Positional order of pre-existing fields is unchanged.
    assert [f.name for f in dataclasses.fields(Pad)][:12] == [
        "refdes",
        "pin",
        "net",
        "layer",
        "x_mm",
        "y_mm",
        "width_mm",
        "height_mm",
        "drill_mm",
        "plated",
        "copper_polygons",
        "drill_outline_mm",
    ]


def test_ir_new_fields_roundtrip():
    rules = BoardDesignRules(edge_clearance_mm=0.3, min_track_angle_deg=45.0)
    assert rules.to_compact_dict() == {
        "source": "board",
        "edge_clearance_mm": 0.3,
        "min_track_angle_deg": 45.0,
    }
    comp = Component("U1", "c1", "TopLayer", 1.0, 2.0, model_3d=Model3DBinding("abc", "QFN-32"))
    hash(comp)
    text = SilkscreenText("TopSilkLayer", "U1", 1.0, 2.0, 1.0)
    assert text.origin == "L" and text.angle_deg == 0.0
    board = BoardGeometry(name="b", components=[comp], silkscreen_texts=[text])
    payload = dumps_canonical(board)
    assert "QFN-32" in payload and "TopSilkLayer" in payload


def test_schematic_snapshot_and_mesh():
    snap = SchematicLayoutSnapshot(
        pins=[
            SheetPinTip("R1", "2", 0, 0, net="VCC"),
            SheetPinTip("R1", "1", 0, 0, net="GND"),
            SheetPinTip("R2", "1", 0, 0, no_connect=True),
        ]
    )
    assert snap.netlist() == {"R1": {"1": "GND", "2": "VCC"}}
    assert list(snap.pins_by_net()) == ["GND", "VCC"]
    assert math.isclose(sheet_to_mm(10), 2.54)

    mesh = Mesh3DSnapshot([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]])
    assert mesh.vertices.dtype == np.float64 and mesh.faces.dtype == np.int64
    assert mesh.vertex_count == 3 and mesh.face_count == 1
    with pytest.raises(ValueError):
        Mesh3DSnapshot(np.zeros((3, 3)), np.array([[0, 1, 3]]))

    anchor = Component3DAnchor("U1", "top", 0.0, 0.0)
    assert not anchor.has_model and anchor.exported


def test_gate_report_verdicts_and_exit_codes():
    rep = GateReport("padcheck", scope="pads")
    assert rep.build()["verdict"] == "pass"
    out = rep.build()
    assert out["schema"] == "eprjphys-gate-padcheck/1"
    assert out["ok"] is True and exit_code(out) == EXIT_OK

    rep.warning("SAME_NET_GAP", "gap", refdes=("R1", "R2"), at_mm=(1.23456, 2.0))
    out = rep.build()
    assert out["verdict"] == "conditional" and exit_code(out) == EXIT_OK
    assert out["findings"][0]["at_mm"] == [1.2346, 2.0]

    rep.error("SHORT", "short", nets=("A", "B"), metrics={"gap_mm": 0.123456})
    out = rep.build()
    assert out["verdict"] == "fail" and out["ok"] is False
    assert [f["code"] for f in out["findings"]] == ["SHORT", "SAME_NET_GAP"]
    assert out["findings"][0]["metrics"] == {"gap_mm": 0.1235}
    assert out["summary"] == {"errors": 1, "warnings": 1, "infos": 0, "skipped": 0}
    assert exit_code(out) == EXIT_BLOCKING


def test_gate_report_skipped_is_conditional_and_extra_summary():
    rep = GateReport("assertions")
    rep.skip("rows[0]", "no tolerance declared")
    rep.summary(score=92)
    out = rep.build()
    assert out["verdict"] == "conditional"
    assert out["skipped"] == [{"item": "rows[0]", "reason": "no tolerance declared"}]
    assert out["summary"]["score"] == 92
    assert exit_code(out, min_score=90) == EXIT_OK
    assert exit_code(out, min_score=95) == EXIT_BLOCKING


def test_strict_promotion():
    rep = GateReport("collision", strict=True, strict_codes={"NO_3D_MODEL"})
    rep.warning("NO_3D_MODEL", "missing")
    rep.warning("OTHER", "kept")
    out = rep.build()
    sev = {f["code"]: f["severity"] for f in out["findings"]}
    assert sev == {"NO_3D_MODEL": "error", "OTHER": "warning"}
    assert out["findings"][0]["strict_promoted"] is True
    assert out["verdict"] == "fail"

    plain = [GateFinding("X", "warn", "m")]
    assert promote_strict(plain, strict=False)[0].severity == "warning"
    assert promote_strict(plain, strict=True)[0].severity == "error"
    with pytest.raises(ValueError):
        GateFinding("X", "fatal", "m")


def test_not_runnable_report():
    out = not_runnable_report("electrical", "no schematic")
    assert out["runnable"] is False and out["verdict"] == "fail"
    assert exit_code(out) == EXIT_NOT_RUNNABLE
