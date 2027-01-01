"""Deterministic tests for the ``dfm`` gate (``solvers/copper_dfm.py``, D001-D014).

Fixtures mirror the reference ``test/dfm.js`` of easyeda/easyeda-eprj3-skill: a
1000 x 1000 mil board, coordinates written in mil and converted to mm.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from eprjphys.core.gate_findings import EXIT_BLOCKING, EXIT_OK, exit_code
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    PourRegion,
    SilkscreenText,
    TraceSegment,
    Via,
)
from eprjphys.solvers.copper_dfm import (
    DFM_DEFAULTS_MIL,
    DFM_RULE_WEIGHTS,
    DFM_RULES,
    component_body_box,
    resolve_dfm_rules,
    run_copper_dfm,
    silkscreen_text_box,
)
from helpers.board_builders import make_board, make_component_body, rect
from helpers.gate_assertions import assert_no_forbidden_imports, finding_codes, findings_for_code

MIL = 0.0254


def _m(v: float) -> float:
    return v * MIL


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return rect(x0, y0, x1, y1, closed=False)


def _board(*, pour: bool = True, size_mil: float = 1000.0) -> BoardGeometry:
    """Reference fixture: square board plus a GND pour so D005/D006 stay quiet."""
    s = _m(size_mil)
    board = make_board(name="dfm_fixture", width=s, height=s, closed_outline=False)
    if pour:
        board.pours = [PourRegion("po1", "GND", "Top Layer", _rect(0.0, 0.0, s, s))]
    return board


def _pad(
    num: str,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    net: str = "",
    hole: float = 0.0,
    layer: str = "Top Layer",
    ref: str = "R1",
) -> Pad:
    return Pad(
        ref,
        num,
        net,
        "Multi-Layer" if hole else layer,
        _m(x),
        _m(y),
        _m(w),
        _m(h),
        drill_mm=_m(hole),
    )


def _via(
    x: float = 700, y: float = 700, dia: float = 24, hole: float = 12, net: str = "SIG"
) -> Via:
    return Via(
        net,
        _m(x),
        _m(y),
        drill_mm=_m(hole),
        pad_mm=_m(dia),
        start_layer="Top Layer",
        end_layer="Bottom Layer",
    )


def _track(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    net: str = "SIG",
    layer: str = "Top Layer",
    width: float = 8,
) -> TraceSegment:
    return TraceSegment(net, layer, (_m(x1), _m(y1)), (_m(x2), _m(y2)), _m(width))


def _text(
    x: float,
    y: float,
    text: str,
    *,
    layer: str = "Top Silkscreen",
    size: float = 60,
    angle: float = 0.0,
    origin: str = "CENTER_MIDDLE",
) -> SilkscreenText:
    return SilkscreenText(layer, text, _m(x), _m(y), _m(size), angle, origin)


_codes = finding_codes
_for = findings_for_code


# ---------------------------------------------------------------------------
# Rule table, defaults and layering
# ---------------------------------------------------------------------------


def test_rule_table_matches_reference() -> None:
    assert sorted(DFM_RULES) == [f"D{i:03d}" for i in range(1, 15)]
    assert DFM_RULE_WEIGHTS == {
        "D001": 12,
        "D002": 8,
        "D003": 8,
        "D004": 12,
        "D005": 10,
        "D006": 4,
        "D007": 2,
        "D008": 2,
        "D009": 6,
        "D010": 3,
        "D011": 2,
        "D012": 2,
        "D013": 6,
        "D014": 6,
    }
    assert DFM_RULES["D009"][0] == "error"
    for code in ("D010", "D011", "D012"):
        assert DFM_RULES[code][0] == "warning"
    assert DFM_DEFAULTS_MIL["minDrill"] == 12
    assert DFM_DEFAULTS_MIL["minRing"] == 4
    assert DFM_DEFAULTS_MIL["minAngle"] == 45


def test_solver_does_not_import_adapters_or_heavy_deps() -> None:
    assert_no_forbidden_imports(("padcheck_2d.py", "copper_dfm.py"))


def test_default_rules_and_six_pcb_rule_keys_in_mil() -> None:
    board = _board()
    base = resolve_dfm_rules(board)
    assert base.clearance_mm == pytest.approx(_m(10))
    assert base.track_width_mm == pytest.approx(_m(8))
    assert base.edge_clearance_mm == pytest.approx(_m(12))
    assert base.min_drill_mm == pytest.approx(0.30)
    assert base.min_ring_mm == pytest.approx(_m(4))
    assert base.min_angle_deg == 45.0
    assert base.pour_nets == ("GND",)

    design = {
        "pcb": {
            "rules": {
                "clearance": 6,
                "trackWidth": 6,
                "edgeClearance": 20,
                "minDrill": 10,
                "minRing": 5,
                "minAngle": 60,
            },
            "pour": {"net": "AGND"},
        },
        "netClasses": {"POWER": {"width": 30}},
        "nets": {"VCC": {"class": "POWER"}, "MOTOR": {"width": 40}},
        "parts": [{"id": "U1", "pins": {"3": "NC", "4": "SDA"}}],
    }
    r = resolve_dfm_rules(board, design=design)
    assert r.clearance_mm == pytest.approx(_m(6))
    assert r.track_width_mm == pytest.approx(_m(6))
    assert r.edge_clearance_mm == pytest.approx(_m(20))
    assert r.min_drill_mm == pytest.approx(_m(10))
    assert r.min_ring_mm == pytest.approx(_m(5))
    assert r.min_angle_deg == 60.0
    assert r.pour_nets == ("AGND",)
    assert r.net_widths_mm == {"VCC": pytest.approx(_m(30)), "MOTOR": pytest.approx(_m(40))}
    assert r.no_connect_pins == frozenset({"U1.3"})
    mil = r.to_dict()["pcb_rules_mil"]
    assert mil == {
        "clearance": 6.0,
        "trackWidth": 6.0,
        "edgeClearance": 20.0,
        "minDrill": 10.0,
        "minRing": 5.0,
        "minAngle": 60.0,
    }

    # mm equivalents and explicit overrides win over design.json; strings carry units
    r2 = resolve_dfm_rules(
        board, design=design, rules={"clearance_mm": 0.2, "minRing": "0.15mm", "min_angle_deg": 50}
    )
    assert r2.clearance_mm == pytest.approx(0.2)
    assert r2.min_ring_mm == pytest.approx(0.15)
    assert r2.min_angle_deg == 50.0


def test_board_design_rules_feed_defaults_but_not_drill_floor() -> None:
    board = _board()
    board.design_rules = BoardDesignRules(
        min_clearance_mm=0.18,
        min_trace_width_mm=0.2,
        edge_clearance_mm=0.35,
        min_via_drill_mm=0.2,
        min_annular_ring_mm=0.12,
        min_track_angle_deg=50.0,
    )
    r = resolve_dfm_rules(board)
    assert (r.clearance_mm, r.track_width_mm, r.edge_clearance_mm) == pytest.approx(
        (0.18, 0.2, 0.35)
    )
    assert r.min_ring_mm == pytest.approx(0.12)
    assert r.min_angle_deg == 50.0
    assert r.min_drill_mm == pytest.approx(0.30)

    # Combined merge: board.design_rules + design.pcb.rules + explicit rules override.
    design = {"pcb": {"rules": {"clearance": 8, "minDrill": 12, "minRing": 5, "minAngle": 60}}}
    merged = resolve_dfm_rules(board, design=design, rules={"edge_clearance_mm": 0.40})
    assert merged.clearance_mm == pytest.approx(_m(8), rel=1e-4)
    assert merged.track_width_mm == pytest.approx(0.2, rel=1e-4)
    assert merged.edge_clearance_mm == pytest.approx(0.40, rel=1e-4)
    assert merged.min_drill_mm == pytest.approx(_m(12), rel=1e-4)
    assert merged.min_ring_mm == pytest.approx(_m(5), rel=1e-4)
    assert merged.min_angle_deg == 60.0


# ---------------------------------------------------------------------------
# Clean board and score
# ---------------------------------------------------------------------------


def _clean_routed_board() -> BoardGeometry:
    board = _board(pour=False)
    board.pads = [
        _pad("1", 300, 500, 40, 40, net="GND"),
        _pad("2", 400, 500, 40, 40, net="SIG"),
        _pad("1", 600, 500, 40, 40, net="SIG", ref="R2"),
        _pad("2", 700, 500, 40, 40, net="GND", ref="R2"),
    ]
    board.traces = [_track(400, 500, 600, 500, width=10)]
    board.polygons = [CopperPolygon("GND", "Top Layer", _rect(_m(100), _m(100), _m(900), _m(420)))]
    board.polygons.append(
        CopperPolygon("GND", "Top Layer", _rect(_m(250), _m(400), _m(330), _m(540)))
    )
    board.polygons.append(
        CopperPolygon("GND", "Top Layer", _rect(_m(670), _m(400), _m(750), _m(540)))
    )
    return board


def test_clean_board_scores_100() -> None:
    rep = run_copper_dfm(_clean_routed_board())
    assert rep["schema"] == "eprjphys-gate-dfm/1"
    assert rep["findings"] == [], rep["findings"]
    assert rep["summary"]["score"] == 100
    assert rep["summary"]["mode"] == "routed"
    assert rep["verdict"] == "pass"
    assert exit_code(rep, min_score=90) == EXIT_OK
    json.dumps(rep)


def test_score_deducts_weights() -> None:
    # Reference fixture: acute bend (D012) + 8 mil via drill (D009) -> exactly two findings.
    board = _board()
    board.traces = [_track(200, 200, 400, 200), _track(200, 200, 390, 230)]
    board.vias = [_via(hole=8)]
    rep = run_copper_dfm(board, placed_only=True)
    assert sorted(_codes(rep)) == ["D009", "D012"]
    assert rep["summary"]["score"] == 100 - 6 - 2
    assert rep["summary"]["errors"] == 1 and rep["summary"]["warnings"] == 1
    assert exit_code(rep) == EXIT_BLOCKING
    assert exit_code(run_copper_dfm(board, placed_only=True, strict=True)) == EXIT_BLOCKING


def test_not_runnable_without_board() -> None:
    rep = run_copper_dfm(None)  # type: ignore[arg-type]
    assert rep["runnable"] is False and rep["verdict"] == "fail"


# ---------------------------------------------------------------------------
# D001 / D002 / D003 / D005
# ---------------------------------------------------------------------------


def test_d001_spacing_and_intra_footprint_short() -> None:
    board = _board()
    board.pads = [
        # Same footprint, diff nets, overlapping -> shorted land pattern
        _pad("1", 200, 500, 40, 40, net="VCC", ref="U1"),
        _pad("2", 230, 500, 40, 40, net="GND", ref="U1"),
        # Same footprint, diff nets, 5 mil apart -> footprint's own business, silent
        _pad("1", 500, 500, 20, 40, net="A", ref="U2"),
        _pad("2", 525, 500, 20, 40, net="B", ref="U2"),
        # Different parts, diff nets, 5 mil apart -> spacing error
        _pad("1", 700, 500, 20, 40, net="C", ref="U3"),
        _pad("1", 725, 500, 20, 40, net="D", ref="U4"),
        # Different parts, same net, overlapping -> silent
        _pad("1", 700, 800, 20, 40, net="E", ref="U5"),
        _pad("1", 710, 800, 20, 40, net="E", ref="U6"),
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d001 = _for(rep, "D001")
    assert len(d001) == 2
    short = next(f for f in d001 if f["metrics"].get("intra_footprint_short"))
    assert short["refdes"] == ["U1"] and short["nets"] == ["GND", "VCC"]
    spacing = next(f for f in d001 if "gap_mm" in f["metrics"])
    assert spacing["refdes"] == ["U3", "U4"]
    assert spacing["metrics"]["gap_mm"] == pytest.approx(_m(5), abs=1e-4)


def test_d001_unnetted_copper_overlap_and_crossing_tracks() -> None:
    board = _board()
    board.pads = [
        # Cross-part unnetted pads overlapping -> D001 short
        _pad("1", 200, 500, 40, 40, net="", ref="J1"),
        _pad("1", 220, 500, 40, 40, net="", ref="J2"),
        # Cross-part unnetted pads close (5 mil) but non-overlapping -> silent
        _pad("1", 500, 500, 20, 40, net="", ref="J3"),
        _pad("1", 525, 500, 20, 40, net="", ref="J4"),
    ]
    board.traces = [
        # Crossing unnetted tracks -> D001 short
        _track(200, 200, 300, 200, net="", width=10),
        _track(250, 150, 250, 250, net="", width=10),
        # End-to-end connected unnetted tracks sharing a vertex -> silent
        _track(600, 200, 700, 200, net="", width=10),
        _track(700, 200, 700, 300, net="", width=10),
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d001 = _for(rep, "D001")
    assert len(d001) == 2
    pad_short = next(f for f in d001 if f["metrics"].get("pair_kind") == "pad_pad")
    assert pad_short["refdes"] == ["J1", "J2"]
    assert pad_short.get("nets", []) == []
    assert "no net" in pad_short["message"]
    assert pad_short["metrics"]["gap_mm"] == pytest.approx(0.0, abs=1e-9)
    track_short = next(f for f in d001 if f["metrics"].get("pair_kind") == "track_track")
    assert track_short.get("nets", []) == []
    assert "no net" in track_short["message"]
    assert track_short["metrics"]["gap_mm"] == pytest.approx(0.0, abs=1e-9)


def test_d001_intra_footprint_mixed_net_short_and_same_pin_exempt() -> None:
    board = _board()
    board.pads = [
        # Same footprint, netted + unnetted overlapping -> intra-footprint D001 short
        _pad("1", 200, 500, 40, 40, net="VCC_3V3", ref="U1"),
        _pad("2", 220, 500, 40, 40, net="", ref="U1"),
        # Same footprint, same pin split copper primitives overlapping -> silent
        _pad("1", 500, 500, 40, 40, net="", ref="U2"),
        _pad("1", 510, 500, 40, 40, net="", ref="U2"),
        # Same footprint, non-overlapping unnetted mechanical pads -> silent
        _pad("1", 700, 500, 20, 40, net="", ref="U3"),
        _pad("2", 730, 500, 20, 40, net="", ref="U3"),
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d001 = _for(rep, "D001")
    assert len(d001) == 1
    short = d001[0]
    assert short["metrics"].get("intra_footprint_short") is True
    assert short["refdes"] == ["U1"]
    assert short["nets"] == ["VCC_3V3"]
    assert "VCC_3V3" in short["message"] and "no net" in short["message"]


def test_d001_ignores_different_layers() -> None:
    board = _board()
    board.traces = [
        _track(200, 300, 600, 300, net="A"),
        _track(200, 305, 600, 305, net="B", layer="Bottom Layer"),
    ]
    assert "D001" not in _codes(run_copper_dfm(board, placed_only=True))
    board.traces[1] = _track(200, 312, 600, 312, net="B")
    assert "D001" in _codes(run_copper_dfm(board, placed_only=True))


def test_d001_rectangular_gnd_polygon_vertex_invariance_and_d004_consistency() -> None:
    x0, y0, x1, y1 = _m(100), _m(100), _m(900), _m(900)
    variants = (
        ((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)),
        ((x0, y0), ((x0 + x1) / 2.0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)),
    )
    scores: list[float] = []
    d001_counts: list[int] = []
    for exterior in variants:
        board = _board(pour=False)
        board.pads = [
            _pad("1", 250, 250, 40, 40, net="GND", ref="U1"),
            _pad("1", 750, 250, 40, 40, net="GND", ref="U2"),
            _pad("1", 300, 600, 40, 40, net="VCC", ref="R1"),
            _pad("1", 700, 600, 40, 40, net="VCC", ref="R2"),
        ]
        board.traces = [_track(300, 600, 700, 600, net="VCC", width=10)]
        board.polygons = [CopperPolygon("GND", "Top Layer", exterior)]

        rep = run_copper_dfm(board)
        d001 = _for(rep, "D001")
        assert rep["ok"] is False
        assert rep["verdict"] == "fail"
        assert "D004" not in _codes(rep)
        assert rep["summary"]["pour_joined_pads"] == 2
        assert len(d001) == 3
        for finding in d001:
            assert finding["severity"] == "error"
            assert finding["nets"] == ["GND", "VCC"]
            assert finding["metrics"]["gap_mm"] == pytest.approx(0.0, abs=1e-9)
            assert "0.0000 mm" in finding["message"]
        scores.append(rep["summary"]["score"])
        d001_counts.append(len(d001))

    assert d001_counts == [3, 3, 3]
    assert len(set(scores)) == 1


def test_d001_rectangular_gnd_polygon_respects_safe_clearance() -> None:
    board = _board(pour=False)
    board.pads = [
        _pad("1", 250, 250, 40, 40, net="GND", ref="U1"),
        _pad("1", 750, 250, 40, 40, net="GND", ref="U2"),
        _pad("1", 300, 600, 40, 40, net="VCC", ref="R1"),
        _pad("1", 700, 600, 40, 40, net="VCC", ref="R2"),
    ]
    board.traces = [_track(300, 600, 700, 600, net="VCC", width=10)]
    board.polygons = [CopperPolygon("GND", "Top Layer", _rect(_m(100), _m(100), _m(900), _m(400)))]

    rep = run_copper_dfm(board)
    assert rep["ok"] is True
    assert "D001" not in _codes(rep)
    assert "D004" not in _codes(rep)
    assert rep["summary"]["pour_joined_pads"] == 2
    assert rep["summary"]["score"] == 100


def test_d002_board_and_per_net_floor() -> None:
    board = _board()
    board.traces = [
        _track(100, 200, 300, 200, net="SIG", width=6),
        _track(100, 400, 300, 400, net="VCC", width=12),
        _track(100, 600, 300, 600, net="OK", width=8),
    ]
    design = {"nets": {"VCC": {"width": 20}}}
    rep = run_copper_dfm(board, design=design, placed_only=True)
    assert sorted(f["nets"][0] for f in _for(rep, "D002")) == ["SIG", "VCC"]

    # Dict-shaped pcb.rules.trackWidth (default + per-net override)
    dict_design = {"pcb": {"rules": {"trackWidth": {"default": 8, "VCC": 20}}}}
    rep_dict = run_copper_dfm(board, design=dict_design, placed_only=True)
    assert sorted(f["nets"][0] for f in _for(rep_dict, "D002")) == ["SIG", "VCC"]

    assert "D002" not in _codes(
        run_copper_dfm(
            board,
            design=design,
            rules={"trackWidth": 6, "netWidths": {"VCC": 12}},
            placed_only=True,
        )
    )


def test_d003_real_outline_polygon_and_cutout() -> None:
    board = _board()
    # L-shaped board: the notch top-right is outside although inside the bbox.
    board.outline = BoardOutline(
        exterior_mm=(
            (0, 0),
            (_m(1000), 0),
            (_m(1000), _m(500)),
            (_m(500), _m(500)),
            (_m(500), _m(1000)),
            (0, _m(1000)),
        ),
        cutouts_mm=(_rect(_m(200), _m(200), _m(300), _m(300)),),
    )
    board.pads = [
        _pad("1", 800, 800, 40, 40, net="A"),  # inside bbox, outside polygon
        _pad("1", 800, 250, 40, 40, net="B", ref="R2"),  # clear
        _pad("1", 320, 250, 20, 20, net="C", ref="R3"),  # 0 mil-ish from cutout edge
        _pad("1", 10, 700, 10, 10, net="D", ref="R4"),  # 5 mil from left edge
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d003 = {f["refdes"][0]: f for f in _for(rep, "D003")}
    assert set(d003) == {"R1", "R3", "R4"}
    assert "crosses" in d003["R1"]["message"]
    assert d003["R4"]["metrics"]["edge_gap_mm"] == pytest.approx(_m(5), abs=1e-4)


def test_d005_missing_and_degenerate_outline() -> None:
    board = _board()
    board.outline = None
    rep = run_copper_dfm(board, placed_only=True)
    assert _codes(rep) == ["D005"]
    assert rep["summary"]["score"] == 90
    assert "D005" in _codes(run_copper_dfm(_board(size_mil=80), placed_only=True))
    assert "D005" not in _codes(run_copper_dfm(_board(size_mil=100), placed_only=True))


# ---------------------------------------------------------------------------
# D004: pours count only where real filled copper covers the pad
# ---------------------------------------------------------------------------


def _two_gnd_pads() -> BoardGeometry:
    board = _board(pour=False)
    board.pads = [
        _pad("1", 200, 500, 40, 40, net="GND"),
        _pad("1", 800, 500, 40, 40, net="GND", ref="R2"),
    ]
    board.vias = [_via(500, 900, net="GND")]  # routed board, but nothing joins the pads
    return board


def test_d004_unfilled_pour_outline_does_not_connect() -> None:
    board = _two_gnd_pads()
    board.pours = [PourRegion("p1", "GND", "Top Layer", _rect(0, 0, _m(1000), _m(1000)))]
    rep = run_copper_dfm(board)
    d004 = _for(rep, "D004")
    assert len(d004) == 1 and d004[0]["metrics"]["group_count"] == 2


def test_d004_filled_pour_on_wrong_layer_does_not_connect() -> None:
    board = _two_gnd_pads()
    board.polygons = [CopperPolygon("GND", "Bottom Layer", _rect(0, 0, _m(1000), _m(1000)))]
    assert "D004" in _codes(run_copper_dfm(board), "error")


def test_d004_border_only_fill_that_misses_pads_does_not_connect() -> None:
    board = _two_gnd_pads()
    s = _m(1000)
    frame = CopperPolygon(
        "GND", "Top Layer", _rect(0, 0, s, s), holes_mm=(_rect(_m(50), _m(50), _m(950), _m(950)),)
    )
    board.polygons = [frame]
    assert "D004" in _codes(run_copper_dfm(board), "error")


def test_d004_filled_pour_covering_pads_connects() -> None:
    board = _two_gnd_pads()
    board.polygons = [CopperPolygon("GND", "Top Layer", _rect(_m(100), _m(400), _m(900), _m(600)))]
    rep = run_copper_dfm(board)
    assert "D004" not in _codes(rep)
    assert rep["summary"]["pour_joined_pads"] == 2


def test_d004_tracks_and_vias_connect_across_layers() -> None:
    board = _board()
    board.pads = [
        _pad("1", 200, 500, 40, 40, net="SIG"),
        _pad("1", 800, 500, 40, 40, net="SIG", ref="R2", layer="Bottom Layer"),
    ]
    board.traces = [_track(200, 500, 500, 500)]
    board.vias = [_via(500, 500)]
    assert "D004" in _codes(run_copper_dfm(board))
    board.traces.append(_track(500, 500, 800, 500, layer="Bottom Layer"))
    assert "D004" not in _codes(run_copper_dfm(board))


def test_d004_skipped_on_placed_only_board() -> None:
    board = _board(pour=False)
    board.pads = [
        _pad("1", 200, 500, 40, 40, net="SIG"),
        _pad("1", 800, 500, 40, 40, net="SIG", ref="R2"),
    ]
    rep = run_copper_dfm(board)
    assert rep["summary"]["mode"] == "placed-only"
    assert "D004" not in _codes(rep)
    assert [s["item"] for s in rep["skipped"]] == ["D004"]
    assert rep["verdict"] == "conditional"


# ---------------------------------------------------------------------------
# D006 / D007 / D008 / D009 / D010
# ---------------------------------------------------------------------------


def test_d006_ground_pour_presence() -> None:
    board = _board(pour=False)
    board.pads = [_pad("1", 300, 500, 40, 40, net="GND")]
    board.traces = [_track(300, 500, 400, 500, net="GND")]
    assert "D006" in _codes(run_copper_dfm(board), "warning")
    board.pours = [PourRegion("p", "VCC", "Top Layer", _rect(0, 0, 1, 1))]
    assert _for(run_copper_dfm(board), "D006")[0]["message"].startswith("The board has copper")
    board.pours = [PourRegion("p", "GND", "Top Layer", _rect(0, 0, 1, 1))]
    assert "D006" not in _codes(run_copper_dfm(board))
    # board without the plane net is not asked for one
    assert "D006" not in _codes(run_copper_dfm(board, ground_nets=["AGND"]))


def test_d007_unnetted_pads_aggregated_and_nc_exempt() -> None:
    board = _board()
    board.pads = [
        _pad("1", 200, 500, 40, 40),
        _pad("2", 300, 500, 40, 40),
        Pad(
            "H1",
            "1",
            "",
            "Multi-Layer",
            _m(800),
            _m(800),
            _m(130),
            _m(130),
            drill_mm=_m(125),
            plated=False,
        ),
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d007 = _for(rep, "D007")
    assert len(d007) == 1 and d007[0]["metrics"]["pad_count"] == 2
    design = {"parts": [{"id": "R1", "pins": {"1": "NC", "2": "DNC"}}]}
    assert "D007" not in _codes(run_copper_dfm(board, design=design, placed_only=True))


def test_d008_via_geometry() -> None:
    board = _board()
    board.vias = [_via(300, 300, dia=70, hole=20), _via(600, 600, dia=24, hole=24)]
    rep = run_copper_dfm(board, placed_only=True)
    assert len(_for(rep, "D008")) == 2
    assert all(f["severity"] == "warning" for f in _for(rep, "D008"))


def test_d009_min_drill() -> None:
    board = _board()
    board.vias = [_via(hole=8)]
    rep = run_copper_dfm(board, placed_only=True)
    d = _for(rep, "D009")
    assert len(d) == 1 and d[0]["severity"] == "error" and d[0]["nets"] == ["SIG"]
    assert "D010" not in _codes(rep)
    # 0.30 mm nominal and the shipped 24/12 mil via pass
    board.vias = [Via("SIG", 10, 10, 0.30, 0.60, "Top Layer", "Bottom Layer"), _via()]
    assert "D009" not in _codes(run_copper_dfm(board, placed_only=True))
    # pad drill
    board.vias = []
    board.pads = [_pad("1", 500, 500, 30, 40, hole=8, net="SIG")]
    d = _for(run_copper_dfm(board, placed_only=True), "D009")
    assert d and d[0]["refdes"] == ["R1"]
    # overrides
    board.pads = []
    board.vias = [_via(hole=10)]
    assert "D009" not in _codes(run_copper_dfm(board, rules={"minDrill": 10}, placed_only=True))
    assert "D009" in _codes(run_copper_dfm(board, rules={"minDrill": 13}, placed_only=True))


def test_d010_annular_ring() -> None:
    board = _board()
    board.vias = [_via(dia=16)]
    rep = run_copper_dfm(board, placed_only=True)
    d = _for(rep, "D010")
    assert len(d) == 1 and d[0]["severity"] == "warning"
    assert "D009" not in _codes(rep)
    board.vias = [_via()]
    assert "D010" not in _codes(run_copper_dfm(board, placed_only=True))
    board.vias = []
    board.pads = [_pad("1", 500, 500, 14, 14, hole=12, net="SIG")]
    d = _for(run_copper_dfm(board, placed_only=True), "D010")
    assert d and d[0]["metrics"]["annular_ring_mm"] == pytest.approx(_m(1), abs=1e-4)


def test_d010_standard_plated_slot_pad_annular_ring() -> None:
    board = _board()
    cx, cy = 12.0, 12.0
    slot_outline = _rect(cx - 1.3, cy - 0.4, cx + 1.3, cy + 0.4)  # 2.6 mm x 0.8 mm slot
    # 2.0 mm x 2.0 mm standard plated pad (no copper_polygons) pierced by 2.6 mm slot -> D010
    board.pads = [
        Pad(
            "J1",
            "1",
            "GND",
            "Multi-Layer",
            cx,
            cy,
            2.0,
            2.0,
            drill_mm=0.8,
            plated=True,
            drill_outline_mm=slot_outline,
        )
    ]
    d = _for(run_copper_dfm(board, placed_only=True), "D010")
    assert len(d) == 1
    assert d[0]["refdes"] == ["J1"]
    assert d[0]["metrics"]["annular_ring_mm"] == pytest.approx(0.0, abs=1e-9)

    # 4.0 mm x 2.0 mm standard plated pad safely encloses 2.6 mm x 0.8 mm slot (0.6 mm min ring)
    board.pads = [
        Pad(
            "J1",
            "1",
            "GND",
            "Multi-Layer",
            cx,
            cy,
            4.0,
            2.0,
            drill_mm=0.8,
            plated=True,
            drill_outline_mm=slot_outline,
        )
    ]
    assert "D010" not in _codes(run_copper_dfm(board, placed_only=True))


# ---------------------------------------------------------------------------
# D011 silkscreen text over exposed pads
# ---------------------------------------------------------------------------


def test_d011_same_side_only() -> None:
    board = _board()
    board.pads = [_pad("1", 500, 500, 20, 20, net="A")]
    board.silkscreen_texts = [_text(500, 500, "R1")]
    d = _for(run_copper_dfm(board, placed_only=True), "D011")
    assert len(d) == 1 and d[0]["severity"] == "warning" and d[0]["refdes"] == ["R1"]
    board.silkscreen_texts = [_text(500, 500, "R1", layer="Bottom Silkscreen")]
    assert "D011" not in _codes(run_copper_dfm(board, placed_only=True))
    board.silkscreen_texts = [_text(850, 850, "REV A")]
    assert "D011" not in _codes(run_copper_dfm(board, placed_only=True))


def test_d011_bottom_silk_hits_through_hole_and_bottom_pads() -> None:
    board = _board()
    board.pads = [
        _pad("1", 500, 500, 60, 60, hole=30, net="A"),
        _pad("1", 200, 200, 20, 20, net="B", ref="R2", layer="Bottom Layer"),
    ]
    board.silkscreen_texts = [
        _text(500, 500, "J1", layer="Bottom Silkscreen"),
        _text(200, 200, "R2", layer="Bottom Silkscreen"),
    ]
    assert len(_for(run_copper_dfm(board, placed_only=True), "D011")) == 2


def test_d011_rotated_text_and_one_finding_per_string() -> None:
    board = _board()
    board.pads = [_pad("1", 500, 500, 20, 20, net="A")]
    board.silkscreen_texts = [_text(500, 400, "A" * 24, size=45, angle=90, origin="LEFT_BOTTOM")]
    assert "D011" in _codes(run_copper_dfm(board, placed_only=True))
    # same text unrotated runs to the right of the anchor and misses the pad
    board.silkscreen_texts = [_text(500, 400, "A" * 24, size=45, origin="LEFT_BOTTOM")]
    assert "D011" not in _codes(run_copper_dfm(board, placed_only=True))

    board.pads = [_pad("1", 500, 500, 20, 20, net="A"), _pad("2", 540, 500, 20, 20, net="B")]
    board.silkscreen_texts = [_text(520, 500, "R1 R2")]
    assert len(_for(run_copper_dfm(board, placed_only=True), "D011")) == 1


def test_silkscreen_text_box_estimate() -> None:
    bb = silkscreen_text_box(_text(0, 0, "AB", size=100, origin="CENTER_MIDDLE")).bounds
    assert bb == pytest.approx((_m(-60), _m(-35), _m(60), _m(35)))
    bb = silkscreen_text_box(_text(0, 0, "AB", size=100, origin="L")).bounds
    assert bb == pytest.approx((0, 0, _m(120), _m(70)))
    bb = silkscreen_text_box(_text(0, 0, "AB", size=100, origin="RT")).bounds
    assert bb == pytest.approx((_m(-120), _m(-70), 0, 0))
    assert silkscreen_text_box(_text(0, 0, "")) is None


def test_d011_tented_pad_mask_shrink() -> None:
    board = _board()
    pad = _pad("1", 500, 500, 20, 20, net="A")
    board.pads = [
        Pad(
            pad.refdes,
            pad.pin,
            pad.net,
            pad.layer,
            pad.x_mm,
            pad.y_mm,
            pad.width_mm,
            pad.height_mm,
            solder_mask_expansion_mm=-1.0,
        )
    ]
    board.silkscreen_texts = [_text(500, 500, "R1")]
    assert "D011" not in _codes(run_copper_dfm(board, placed_only=True))


# ---------------------------------------------------------------------------
# D012 acute bends
# ---------------------------------------------------------------------------


def _bend(
    angle_deg: float,
    *,
    at: tuple[float, float] = (300, 300),
    net: str = "SIG",
    layer2: str = "Top Layer",
) -> list[TraceSegment]:
    x, y = at
    ex = x + 200 * math.cos(math.radians(angle_deg))
    ey = y + 200 * math.sin(math.radians(angle_deg))
    return [_track(x + 200, y, x, y, net=net), _track(x, y, ex, ey, net=net, layer=layer2)]


@pytest.mark.parametrize(
    ("angle", "flagged"),
    [
        (30, True),
        (44, True),
        (45, False),
        (60, False),
        (75, False),
        (90, False),
        (0, False),
        (0.5, False),
    ],
)
def test_d012_threshold(angle: float, flagged: bool) -> None:
    board = _board()
    board.traces = _bend(angle)
    d = _for(run_copper_dfm(board, placed_only=True), "D012")
    assert bool(d) is flagged
    if flagged:
        assert d[0]["severity"] == "warning" and d[0]["nets"] == ["SIG"]
        assert d[0]["metrics"]["angle_deg"] == pytest.approx(angle, abs=0.01)


def test_d012_reference_cases() -> None:
    board = _board()
    # 0 deg fold-back (pad stub) is not a wedge
    board.traces = [_track(200, 200, 500, 200), _track(500, 200, 490, 200)]
    assert "D012" not in _codes(run_copper_dfm(board, placed_only=True))
    # different nets / layers are not compared
    board.traces = [_track(200, 200, 400, 200, net="A"), _track(200, 200, 390, 230, net="B")]
    assert "D012" not in _codes(run_copper_dfm(board, placed_only=True))
    board.traces = _bend(30, layer2="Bottom Layer")
    assert "D012" not in _codes(run_copper_dfm(board, placed_only=True))
    # crossing without a shared endpoint is silent
    board.traces = [_track(200, 300, 600, 300), _track(398, 200, 400, 400)]
    assert "D012" not in _codes(run_copper_dfm(board, placed_only=True))
    # 60 deg legal by default, acute under minAngle 65 (pcb.rules)
    board.traces = _bend(60)
    assert "D012" not in _codes(run_copper_dfm(board, placed_only=True))
    design = {"pcb": {"rules": {"minAngle": 65}}}
    assert "D012" in _codes(run_copper_dfm(board, design=design, placed_only=True))


# ---------------------------------------------------------------------------
# D013 / D014 footprint bodies
# ---------------------------------------------------------------------------


def _part(
    ref: str, x: float, y: float, w: float, h: float, angle: float = 0.0, layer: str = "Top Layer"
) -> Component:
    return make_component_body(ref, _m(x), _m(y), _m(w), _m(h), angle_deg=angle, layer=layer)


def test_component_body_box_is_rotated_part_frame_box() -> None:
    body = component_body_box(_part("U1", 500, 500, 200, 100, angle=45), [])
    assert body is not None
    assert body.area == pytest.approx(_m(200) * _m(100), rel=1e-6)


def test_d013_rotated_bodies_and_sides() -> None:
    board = _board()
    # Two 45 deg rotated bodies: their axis-aligned boxes would overlap at 150 mil
    # spacing, but the rotated rectangles do not; at 60 mil they do.
    board.components = [_part("U1", 300, 300, 200, 40, 45), _part("U2", 400, 200, 200, 40, 45)]
    assert "D013" not in _codes(run_copper_dfm(board, placed_only=True))
    board.components = [_part("U1", 300, 300, 200, 40, 45), _part("U2", 340, 300, 200, 40, 45)]
    d = _for(run_copper_dfm(board, placed_only=True), "D013")
    assert len(d) == 1 and d[0]["refdes"] == ["U1", "U2"]
    # opposite sides never collide
    board.components[1] = _part("U2", 340, 300, 200, 40, 45, layer="Bottom Layer")
    assert "D013" not in _codes(run_copper_dfm(board, placed_only=True))


def test_d013_pads_only_fallback() -> None:
    board = _board()
    board.components = [
        Component("R1", "c1", "Top Layer", _m(300), _m(300)),
        Component("R2", "c2", "Top Layer", _m(330), _m(300)),
    ]
    board.pads = [
        _pad("1", 280, 300, 30, 30, net="A"),
        _pad("2", 320, 300, 30, 30, net="B"),
        _pad("1", 310, 325, 30, 30, net="C", ref="R2"),
        _pad("2", 350, 325, 30, 30, net="D", ref="R2"),
    ]
    # pads-only boxes: R1 y 285..315, R2 y 310..340 -> overlap
    assert "D013" in _codes(run_copper_dfm(board, placed_only=True))
    board.pads[2:] = [
        _pad("1", 310, 360, 30, 30, net="C", ref="R2"),
        _pad("2", 350, 360, 30, 30, net="D", ref="R2"),
    ]
    assert "D013" not in _codes(run_copper_dfm(board, placed_only=True))


def test_d014_body_outside_board() -> None:
    board = _board()
    board.components = [_part("J1", 980, 500, 100, 100), _part("U1", 500, 500, 100, 100)]
    d = _for(run_copper_dfm(board, placed_only=True), "D014")
    assert [f["refdes"] for f in d] == [["J1"]]
    assert d[0]["metrics"]["outside_area_mm2"] > 0


def test_report_is_deterministic() -> None:
    board = _clean_routed_board()
    board.vias = [_via(hole=8), _via(200, 800, dia=16)]
    board.traces.extend(_bend(30, at=(200, 700)))
    a = json.dumps(run_copper_dfm(board), sort_keys=True)
    b = json.dumps(run_copper_dfm(board), sort_keys=True)
    assert a == b


def test_rule_catalog_scope_and_unique_fix_overrides() -> None:
    clean = run_copper_dfm(_clean_routed_board())
    assert clean["rule_catalog"] == {}

    # D005 / D006 retain no_locate_reason_zh; localized findings omit it.
    no_outline = _board(pour=False)
    no_outline.outline = None
    no_outline.pads = [_pad("1", 300, 500, 40, 40, net="GND")]
    no_outline.traces = [_track(300, 500, 400, 500, net="GND")]
    rep_global = run_copper_dfm(no_outline)
    assert set(rep_global["rule_catalog"]) == {"D005", "D006"}
    for f in rep_global["findings"]:
        assert f["metrics"]["location_scope"] == "board_global"
        assert f["metrics"].get("no_locate_reason_zh")

    # D001 intra-footprint short keeps unique fix; standard spacing omits repeated fix.
    board = _board()
    board.pads = [
        _pad("1", 200, 500, 40, 40, net="VCC", ref="U1"),
        _pad("2", 230, 500, 40, 40, net="GND", ref="U1"),
        _pad("1", 700, 500, 20, 40, net="C", ref="U3"),
        _pad("1", 725, 500, 20, 40, net="D", ref="U4"),
    ]
    rep = run_copper_dfm(board, placed_only=True)
    d001 = _for(rep, "D001")
    short = next(f for f in d001 if f["metrics"].get("intra_footprint_short"))
    spacing = next(f for f in d001 if "gap_mm" in f["metrics"])
    assert "U1" in short.get("fix", "")
    assert "fix" not in spacing
    assert "no_locate_reason_zh" not in spacing["metrics"]
    assert rep["rule_catalog"]["D001"]["fix"]


def test_demo_board_rule_catalog_and_compact_payload_size() -> None:
    from eprjphys.adapters import load_board

    demo_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "eprjphys"
        / "demo"
        / "eprjphys_demo.epro2"
    )
    board = load_board(demo_path)
    rep = run_copper_dfm(board)
    findings = rep["findings"]
    assert findings

    triggered = {f["code"] for f in findings}
    catalog = rep.get("rule_catalog")
    assert isinstance(catalog, dict)
    assert set(catalog) == triggered
    for code, entry in catalog.items():
        assert isinstance(entry, dict), code
        for key in ("rule_name_zh", "why_zh", "fix_zh", "fix"):
            assert isinstance(entry.get(key), str) and entry[key].strip(), (code, key)

    omitted_keys = {
        "rule_name_zh",
        "why_zh",
        "fix_zh",
        "subject_zh",
        "coord_text_zh",
        "message_zh",
        "measured_text_zh",
    }
    for f in findings:
        metrics = f.get("metrics") or {}
        assert omitted_keys.isdisjoint(metrics), (f["code"], omitted_keys & set(metrics))
        if f["code"] not in {"D005", "D006"}:
            assert "no_locate_reason_zh" not in metrics

    payload_bytes = len(
        json.dumps(rep, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    bytes_per_finding = payload_bytes / len(findings)
    assert payload_bytes < 55_000, f"DFM payload too large: {payload_bytes} bytes"
    assert bytes_per_finding < 650, f"DFM payload per finding too large: {bytes_per_finding:.1f} B"

