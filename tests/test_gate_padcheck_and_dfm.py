"""Deterministic tests for padcheck_2d and copper_dfm solvers."""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path

from eprjphys.core.gate_findings import EXIT_BLOCKING, EXIT_OK, exit_code
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    NetInfo,
    Pad,
    PourRegion,
    SilkscreenText,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.copper_dfm import DFM_RULE_WEIGHTS, resolve_dfm_rules, run_copper_dfm
from eprjphys.solvers.padcheck_2d import run_padcheck


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _rotated_rect(
    cx: float, cy: float, w: float, h: float, angle_deg: float
) -> tuple[tuple[float, float], ...]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hw, hh = w / 2.0, h / 2.0
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh), (-hw, -hh)]
    return tuple((cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in corners)


def _base_board(
    *,
    width: float = 40.0,
    height: float = 30.0,
    cutouts: tuple[tuple[tuple[float, float], ...], ...] = (),
) -> BoardGeometry:
    return BoardGeometry(
        name="unit_test_board",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, material="FR4"),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(exterior_mm=_rect(0.0, 0.0, width, height), cutouts_mm=cutouts),
    )


def _codes(report: dict, severity: str | None = None) -> list[str]:
    return [f["code"] for f in report["findings"] if severity is None or f["severity"] == severity]


# ---------------------------------------------------------------------------
# Architecture guardrails
# ---------------------------------------------------------------------------


def test_solvers_have_no_forbidden_imports() -> None:
    forbidden = {"adapters", "trimesh", "FreeCAD", "PIL", "cv2"}
    root = Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "solvers"
    for fname in ("padcheck_2d.py", "copper_dfm.py"):
        tree = ast.parse((root / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = set(alias.name.split("."))
                    assert not (parts & forbidden), f"{fname} imports forbidden {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                parts = set(node.module.split("."))
                assert not (parts & forbidden), f"{fname} imports forbidden {node.module}"


# ---------------------------------------------------------------------------
# padcheck_2d tests
# ---------------------------------------------------------------------------


def test_padcheck_clean_board_passes_and_is_json_serializable() -> None:
    board = _base_board()
    board.pads = [
        Pad("R1", "1", "VCC", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R1", "2", "SIG", "Top Layer", 12.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "SIG", "Top Layer", 16.0, 15.0, 1.0, 1.0),
        Pad("R2", "2", "GND", "Top Layer", 18.0, 15.0, 1.0, 1.0),
    ]
    board.traces = [
        TraceSegment("SIG", "Top Layer", (12.0, 15.0), (16.0, 15.0), 0.25),
    ]
    report = run_padcheck(board)
    assert report["schema"] == "eprjphys-gate-padcheck/1"
    assert report["ok"] is True
    assert report["verdict"] == "pass"
    assert report["findings"] == []
    assert exit_code(report) == EXIT_OK
    # Must be strictly JSON-serializable
    json.dumps(report)


def test_padcheck_same_net_overlap_and_gap() -> None:
    # Different components, same net overlapping -> SAME_NET_OVERLAP error
    board = _base_board()
    board.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 10.6, 10.0, 1.0, 1.0),
    ]
    rep = run_padcheck(board)
    assert "SAME_NET_OVERLAP" in _codes(rep, "error")
    assert rep["ok"] is False

    # Same component same pin split pad -> NOT SAME_NET_OVERLAP
    board_same = _base_board()
    board_same.pads = [
        Pad("U1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
        Pad("U1", "1", "GND", "Top Layer", 10.5, 10.0, 1.0, 1.0),
    ]
    rep_same = run_padcheck(board_same)
    assert "SAME_NET_OVERLAP" not in _codes(rep_same)
    assert "INTRA" not in _codes(rep_same)

    # Different components, same net gap = 0.05 mm (< 0.10 mm) -> SAME_NET_GAP warning
    board_gap = _base_board()
    board_gap.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 11.05, 10.0, 1.0, 1.0),
    ]
    rep_gap = run_padcheck(board_gap)
    assert "SAME_NET_GAP" in _codes(rep_gap, "warning")
    assert rep_gap["ok"] is True
    assert rep_gap["verdict"] == "conditional"

    # Strict mode promotes SAME_NET_GAP warning to error
    rep_strict = run_padcheck(board_gap, strict=True)
    assert "SAME_NET_GAP" in _codes(rep_strict, "error")
    assert rep_strict["ok"] is False


def test_padcheck_short_and_rotated_polygon_pads() -> None:
    # Rotated 45 deg true-polygon pads that are < 0.15 mm apart
    board = _base_board()
    poly_a = CopperPolygon("NET_A", "Top Layer", _rotated_rect(10.0, 10.0, 2.0, 1.0, 45.0))
    poly_b = CopperPolygon("NET_B", "Top Layer", _rotated_rect(11.5, 10.0, 2.0, 1.0, 45.0))
    board.pads = [
        Pad("R1", "1", "NET_A", "Top Layer", 10.0, 10.0, 2.0, 1.0, copper_polygons=(poly_a,)),
        Pad("R2", "1", "NET_B", "Top Layer", 11.5, 10.0, 2.0, 1.0, copper_polygons=(poly_b,)),
    ]
    rep = run_padcheck(board)
    assert "SHORT" in _codes(rep, "error")

    # Diff-net pads 0.18 mm apart -> SHORT warning (< 0.20 mm, >= 0.15 mm)
    board_warn = _base_board()
    board_warn.pads = [
        Pad("R1", "1", "NET_A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.01),
        Pad("R2", "1", "NET_B", "Top Layer", 11.18, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.01),
    ]
    rep_warn = run_padcheck(board_warn)
    assert "SHORT" in _codes(rep_warn, "warning")
    assert "SHORT" not in _codes(rep_warn, "error")


def test_padcheck_pad_via_hole_pad_and_hole_hole() -> None:
    board = _base_board()
    # Pad at (10, 10) width 1.0 -> edge at x=10.5
    # Diff-net via at (10.9, 10.0) pad_mm=0.6 (r=0.3 -> edge at 10.6 -> dist=0.10 < 0.15 -> PAD_VIA)
    # drill_mm=0.3 (r=0.15 -> hole edge at 10.75 -> dist to pad edge=0.25 >= 0.20)
    # Second via at (11.2, 10.0) drill_mm=0.3 -> hole-hole wall dist < 0.30 -> HOLE_HOLE
    # First via at (10.8, 10.0) drill_mm=0.3 -> hole edge at 10.65 -> dist < 0.20 -> HOLE_PAD
    board.pads = [
        Pad("R1", "1", "VCC", "Top Layer", 10.0, 10.0, 1.0, 1.0),
    ]
    board.vias = [
        Via(
            "GND",
            10.8,
            10.0,
            drill_mm=0.30,
            pad_mm=0.55,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        ),
        Via(
            "GND",
            11.2,
            10.0,
            drill_mm=0.30,
            pad_mm=0.55,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        ),
    ]
    rep = run_padcheck(board)
    codes = set(_codes(rep, "error"))
    assert "PAD_VIA" in codes
    assert "HOLE_PAD" in codes
    assert "HOLE_HOLE" in codes


def test_padcheck_mask_merge_and_mask_dam() -> None:
    # Two diff-net pads 0.22 mm copper gap, mask expansion 0.12 mm each -> mask openings merge!
    board_merge = _base_board()
    board_merge.pads = [
        Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.12),
        Pad("R2", "1", "B", "Top Layer", 11.22, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.12),
    ]
    rep_merge = run_padcheck(board_merge)
    assert "MASK_MERGE" in _codes(rep_merge, "error")

    # Copper gap 0.22 mm, mask exp 0.08 mm each -> dam = 0.06 mm (< 0.10 mm) -> MASK_DAM warn
    board_dam = _base_board()
    board_dam.pads = [
        Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
        Pad("R2", "1", "B", "Top Layer", 11.22, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
    ]
    rep_dam = run_padcheck(board_dam)
    assert "MASK_DAM" in _codes(rep_dam, "warning")
    assert "MASK_MERGE" not in _codes(rep_dam)

    # Tented via next to pad does NOT trigger MASK_MERGE; untented via DOES
    board_via = _base_board()
    board_via.pads = [
        Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.05),
    ]
    board_via.vias = [
        Via(
            "B",
            10.95,
            10.0,
            drill_mm=0.30,
            pad_mm=0.60,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
            solder_mask_expansion_mm=-0.5,  # tented
        ),
    ]
    assert "MASK_MERGE" not in _codes(run_padcheck(board_via))

    board_via.vias = [
        Via(
            "B",
            10.95,
            10.0,
            drill_mm=0.30,
            pad_mm=0.60,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
            solder_mask_expansion_mm=0.15,  # untented -> merges with pad mask
        ),
    ]
    assert "MASK_MERGE" in _codes(run_padcheck(board_via), "error")


def test_padcheck_layer48_body_over_exposed_pad_and_untented_via() -> None:
    board = _base_board()
    # U1 has Layer 48 body covering [10, 16] x [10, 16]
    board.components = [
        Component(
            refdes="U1",
            component_id="c1",
            layer="Top Layer",
            x_mm=13.0,
            y_mm=13.0,
            footprint_graphics=(
                FootprintGraphic(
                    layer="Layer 48 Component Body",
                    paths_mm=(_rect(10.0, 10.0, 16.0, 16.0),),
                    width_mm=0.1,
                    filled=True,
                ),
            ),
        ),
    ]
    # Own pad -> OK; R2 pad -> BODY error; tented via -> OK; untented via -> BODY error
    board.pads = [
        Pad("U1", "1", "VCC", "Top Layer", 11.0, 11.0, 0.8, 0.8),
        Pad("R2", "1", "SIG", "Top Layer", 14.0, 14.0, 0.8, 0.8),
    ]
    board.vias = [
        Via(
            "GND", 12.0, 14.0, 0.3, 0.6, "Top Layer", "Bottom Layer", solder_mask_expansion_mm=-0.5
        ),
        Via(
            "GND", 14.0, 11.5, 0.3, 0.6, "Top Layer", "Bottom Layer", solder_mask_expansion_mm=0.05
        ),
    ]
    rep = run_padcheck(board)
    body_findings = [f for f in rep["findings"] if f["code"] == "BODY"]
    assert len(body_findings) == 2
    assert all(f["severity"] == "error" for f in body_findings)
    kinds = {f["metrics"]["target_kind"] for f in body_findings}
    assert kinds == {"pad", "untented_via"}


def test_padcheck_edge_hole_edge_and_cutout() -> None:
    cutout = _rect(18.0, 12.0, 24.0, 18.0)
    board = _base_board(width=40.0, height=30.0, cutouts=(cutout,))
    board.pads = [
        # Inside cutout -> CUTOUT error
        Pad("R1", "1", "A", "Top Layer", 21.0, 15.0, 1.0, 1.0),
        # 0.15 mm from cutout left edge (x=18.0): edge at 17.85 -> CUTOUT warn
        Pad("R2", "1", "B", "Top Layer", 17.35, 15.0, 1.0, 1.0),
        # 0.05 mm from board left edge (x=0.0): center 0.55, half-width 0.5 -> EDGE error
        Pad("R3", "1", "C", "Top Layer", 0.55, 5.0, 1.0, 1.0),
        # THT drill 0.05 mm from board bottom edge (y=0.0) -> HOLE_EDGE error
        Pad("J1", "1", "D", "Multi-Layer", 10.0, 0.55, 1.4, 1.4, drill_mm=1.0),
    ]
    rep = run_padcheck(board)
    assert "CUTOUT" in _codes(rep, "error")
    assert "CUTOUT" in _codes(rep, "warning")
    assert "EDGE" in _codes(rep, "error")
    assert "HOLE_EDGE" in _codes(rep, "error")


def test_padcheck_track_clear_and_intra() -> None:
    board = _base_board()
    # Diff-net tracks w=0.20 mm, center dist 0.30 mm -> gap 0.10 mm < 6 mil -> TRACK_CLEAR error
    # Third track 0.38 mm from second -> edge gap 0.18 mm (< 0.20 mm) -> TRACK_CLEAR warn
    board.traces = [
        TraceSegment("N1", "Top Layer", (5.0, 10.0), (15.0, 10.0), 0.20),
        TraceSegment("N2", "Top Layer", (5.0, 10.30), (15.0, 10.30), 0.20),
        TraceSegment("N3", "Top Layer", (5.0, 10.68), (15.0, 10.68), 0.20),
    ]
    # Intra-component pads: gap 0.05 mm -> INTRA error; gap 0.10 mm -> INTRA warn
    board.pads = [
        Pad("U1", "1", "P1", "Top Layer", 25.0, 15.0, 0.4, 0.8),
        Pad("U1", "2", "P2", "Top Layer", 25.45, 15.0, 0.4, 0.8),
        Pad("U1", "3", "P3", "Top Layer", 25.95, 15.0, 0.4, 0.8),
    ]
    rep = run_padcheck(board)
    assert "TRACK_CLEAR" in _codes(rep, "error")
    assert "TRACK_CLEAR" in _codes(rep, "warning")
    assert "INTRA" in _codes(rep, "error")
    assert "INTRA" in _codes(rep, "warning")


# ---------------------------------------------------------------------------
# copper_dfm tests (D001-D014)
# ---------------------------------------------------------------------------


def test_dfm_clean_board_scores_100() -> None:
    board = _base_board()
    board.nets = {"GND": NetInfo("GND", is_ground=True), "SIG": NetInfo("SIG")}
    board.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R1", "2", "SIG", "Top Layer", 13.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "SIG", "Top Layer", 20.0, 15.0, 1.0, 1.0),
        Pad("R2", "2", "GND", "Top Layer", 23.0, 15.0, 1.0, 1.0),
    ]
    board.traces = [
        TraceSegment("SIG", "Top Layer", (13.0, 15.0), (20.0, 15.0), 0.25),
    ]
    board.polygons = [
        CopperPolygon(
            "GND",
            "Top Layer",
            _rect(5.0, 5.0, 35.0, 25.0),
            holes_mm=(_rect(12.0, 14.0, 21.0, 16.0),),
        ),
    ]
    board.vias = [
        Via(
            "GND",
            10.0,
            10.0,
            drill_mm=0.30,
            pad_mm=0.60,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        ),
    ]
    rep = run_copper_dfm(board)
    assert rep["schema"] == "eprjphys-gate-dfm/1"
    assert rep["ok"] is True
    assert rep["verdict"] == "pass"
    assert rep["summary"]["score"] == 100
    assert rep["findings"] == []
    assert exit_code(rep, min_score=90) == EXIT_OK
    json.dumps(rep)


def test_dfm_d001_intra_footprint_overlap_short_and_clearance() -> None:
    board = _base_board()
    # Intra-footprint diff-net overlapping pads -> D001 error
    # Non-overlapping tight intra-footprint pads (0.10 mm gap) -> NOT D001
    board.pads = [
        Pad("U1", "1", "VCC", "Top Layer", 10.0, 15.0, 0.8, 0.8),
        Pad("U1", "2", "GND", "Top Layer", 10.5, 15.0, 0.8, 0.8),
        Pad("U2", "1", "A", "Top Layer", 20.0, 15.0, 0.4, 0.8),
        Pad("U2", "2", "B", "Top Layer", 20.5, 15.0, 0.4, 0.8),
    ]
    rep = run_copper_dfm(board)
    d001 = [f for f in rep["findings"] if f["code"] == "D001"]
    assert len(d001) == 1
    assert d001[0]["refdes"] == ["U1"]
    assert d001[0]["metrics"]["intra_footprint_short"] is True


def test_dfm_d002_global_and_per_net_track_width_via_pcb_rules() -> None:
    board = _base_board()
    board.traces = [
        TraceSegment("SIG", "Top Layer", (5.0, 10.0), (15.0, 10.0), 0.12),  # < 6 mil (0.1524)
        TraceSegment("VCC", "Top Layer", (5.0, 14.0), (15.0, 14.0), 0.30),  # < 20 mil (0.508)
        TraceSegment("OK", "Top Layer", (5.0, 18.0), (15.0, 18.0), 0.25),  # >= 6 mil
    ]
    design = {"pcb": {"rules": {"trackWidth": {"default": 6, "VCC": 20}}}}
    rep = run_copper_dfm(board, design=design)
    d002 = [f for f in rep["findings"] if f["code"] == "D002"]
    flagged_nets = {f["nets"][0] for f in d002}
    assert flagged_nets == {"SIG", "VCC"}


def test_dfm_d003_and_d005_outline_checks() -> None:
    # Missing outline -> D005
    board_no_outline = BoardGeometry(name="no_outline")
    rep_no = run_copper_dfm(board_no_outline)
    assert "D005" in _codes(rep_no, "error")
    assert rep_no["summary"]["score"] == 100 - DFM_RULE_WEIGHTS["D005"]

    # Pad too close to edge -> D003
    board_edge = _base_board()
    board_edge.pads = [Pad("R1", "1", "A", "Top Layer", 0.6, 15.0, 1.0, 1.0)]
    rep_edge = run_copper_dfm(board_edge)
    assert "D003" in _codes(rep_edge, "error")


def test_dfm_d004_true_polygon_pour_connectivity() -> None:
    # Case 1: Unfilled PourRegion ONLY (no filled CopperPolygon) -> MUST fail D004!
    board_unfilled = _base_board()
    board_unfilled.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 25.0, 15.0, 1.0, 1.0),
    ]
    board_unfilled.pours = [
        PourRegion("p1", "GND", "Top Layer", _rect(5.0, 5.0, 35.0, 25.0)),
    ]
    assert "D004" in _codes(run_copper_dfm(board_unfilled), "error")

    # Case 2: Filled CopperPolygon on WRONG layer (Bottom for Top SMD pads) -> MUST fail D004!
    board_wrong_layer = _base_board()
    board_wrong_layer.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 25.0, 15.0, 1.0, 1.0),
    ]
    board_wrong_layer.polygons = [
        CopperPolygon("GND", "Bottom Layer", _rect(5.0, 5.0, 35.0, 25.0)),
    ]
    assert "D004" in _codes(run_copper_dfm(board_wrong_layer), "error")

    # Case 3: Filled CopperPolygon on MATCHING Top Layer covering both pads -> passes D004!
    board_filled = _base_board()
    board_filled.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 25.0, 15.0, 1.0, 1.0),
    ]
    board_filled.polygons = [
        CopperPolygon("GND", "Top Layer", _rect(5.0, 5.0, 35.0, 25.0)),
    ]
    assert "D004" not in _codes(run_copper_dfm(board_filled))


def test_dfm_d006_d007_d008_d009_d010() -> None:
    board = _base_board()
    board.nets = {"GND": NetInfo("GND", is_ground=True)}
    board.pads = [
        Pad("R1", "1", "GND", "Top Layer", 10.0, 15.0, 1.0, 1.0),
        Pad("R2", "1", "GND", "Top Layer", 20.0, 15.0, 1.0, 1.0),
        # Unnetted plated pad -> D007
        Pad("U1", "5", "", "Top Layer", 25.0, 15.0, 1.0, 1.0, plated=True),
        # Non-plated mounting hole -> NOT D007
        Pad("H1", "1", "", "Multi-Layer", 30.0, 15.0, 0.0, 0.0, drill_mm=3.2, plated=False),
    ]
    board.traces = [
        TraceSegment("GND", "Top Layer", (10.0, 15.0), (20.0, 15.0), 0.30),
    ]
    board.vias = [
        # The drill blocks production (D009). Diameter and ring warn (D008, D010).
        Via(
            "GND",
            15.0,
            10.0,
            drill_mm=0.15,
            pad_mm=0.30,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        ),
    ]
    rep = run_copper_dfm(board)
    assert "D006" in _codes(rep, "warning")
    assert _codes(rep, "warning").count("D007") == 1
    assert "D008" in _codes(rep, "warning")
    assert "D009" in _codes(rep, "error")
    assert "D010" in _codes(rep, "warning")
    assert exit_code(rep, min_score=80) == EXIT_BLOCKING


def test_dfm_d011_silkscreen_on_same_side_pad_only() -> None:
    board = _base_board()
    board.pads = [
        Pad("R1", "1", "A", "Top Layer", 10.0, 15.0, 1.2, 1.2),
    ]
    board.silkscreen_texts = [
        # Same side (Top Silkscreen) overlapping pad -> D011 warning
        SilkscreenText("Top Silkscreen", "R1", 9.8, 14.8, font_size_mm=1.0),
        # Opposite side (Bottom Silkscreen) at same XY -> NO D011!
        SilkscreenText("Bottom Silkscreen", "R1", 9.8, 14.8, font_size_mm=1.0),
    ]
    rep = run_copper_dfm(board)
    d011 = [f for f in rep["findings"] if f["code"] == "D011"]
    assert len(d011) == 1
    assert d011[0]["layer"] == "Top Silkscreen"


def test_dfm_d012_acute_angle_vs_legal_angles_and_foldback() -> None:
    board = _base_board()
    # 30 deg acute bend at (10, 10) -> D012 warning
    x30 = 10.0 + 4.0 * math.cos(math.radians(30.0))
    y30 = 10.0 + 4.0 * math.sin(math.radians(30.0))
    # 45 deg bend at (20, 10) -> legal
    x45 = 20.0 + 4.0 * math.cos(math.radians(45.0))
    y45 = 10.0 + 4.0 * math.sin(math.radians(45.0))
    # 60 deg bend at (20, 20) -> legal
    x60 = 20.0 + 4.0 * math.cos(math.radians(60.0))
    y60 = 20.0 + 4.0 * math.sin(math.radians(60.0))
    # 0 deg foldback at (30, 10) -> excluded from D012
    board.traces = [
        TraceSegment("ACUTE", "Top Layer", (14.0, 10.0), (10.0, 10.0), 0.25),
        TraceSegment("ACUTE", "Top Layer", (10.0, 10.0), (x30, y30), 0.25),
        TraceSegment("OK45", "Top Layer", (24.0, 10.0), (20.0, 10.0), 0.25),
        TraceSegment("OK45", "Top Layer", (20.0, 10.0), (x45, y45), 0.25),
        TraceSegment("OK60", "Top Layer", (24.0, 20.0), (20.0, 20.0), 0.25),
        TraceSegment("OK60", "Top Layer", (20.0, 20.0), (x60, y60), 0.25),
        TraceSegment("FOLD", "Top Layer", (34.0, 10.0), (30.0, 10.0), 0.25),
        TraceSegment("FOLD", "Top Layer", (30.0, 10.0), (33.0, 10.0), 0.25),
    ]
    rep = run_copper_dfm(board)
    d012 = [f for f in rep["findings"] if f["code"] == "D012"]
    assert len(d012) == 1
    assert d012[0]["nets"] == ["ACUTE"]
    assert 29.0 <= d012[0]["metrics"]["angle_deg"] <= 31.0


def test_dfm_d013_rotated_body_overlap_and_d014_outside_board() -> None:
    board = _base_board(width=40.0, height=30.0)
    board.components = [
        Component(
            refdes="U1",
            component_id="c1",
            layer="Top Layer",
            x_mm=15.0,
            y_mm=15.0,
            angle_deg=45.0,
            footprint_graphics=(
                FootprintGraphic("Top Layer", (_rotated_rect(15.0, 15.0, 4.0, 2.0, 45.0),), 0.1),
            ),
        ),
        Component(
            refdes="U2",
            component_id="c2",
            layer="Top Layer",
            x_mm=16.5,
            y_mm=15.0,
            angle_deg=45.0,
            footprint_graphics=(
                FootprintGraphic("Top Layer", (_rotated_rect(16.5, 15.0, 4.0, 2.0, 45.0),), 0.1),
            ),
        ),
        # Outside board outline -> D014
        Component(
            refdes="J1",
            component_id="c3",
            layer="Top Layer",
            x_mm=39.5,
            y_mm=15.0,
            footprint_graphics=(
                FootprintGraphic("Top Layer", (_rect(38.0, 13.0, 41.0, 17.0),), 0.1),
            ),
        ),
    ]
    rep = run_copper_dfm(board)
    assert "D013" in _codes(rep, "error")
    assert "D014" in _codes(rep, "error")


def test_dfm_resolve_rules_merges_board_design_and_override() -> None:
    board = _base_board()
    board.design_rules = BoardDesignRules(
        min_clearance_mm=0.18,
        min_trace_width_mm=0.20,
        edge_clearance_mm=0.35,
        min_via_drill_mm=0.25,
        min_annular_ring_mm=0.12,
        min_track_angle_deg=50.0,
    )
    design = {
        "pcb": {
            "rules": {
                "clearance": 8,  # 8 mil = 0.2032 mm
                "minDrill": 12,  # 12 mil = 0.3048 mm
                "minRing": 5,  # 5 mil = 0.127 mm
                "minAngle": 60,
            }
        }
    }
    resolved = resolve_dfm_rules(board, design=design, rules={"edge_clearance_mm": 0.40})
    assert math.isclose(resolved.clearance_mm, 8 * 0.0254, rel_tol=1e-4)
    assert math.isclose(resolved.track_width_mm, 0.20, rel_tol=1e-4)
    assert math.isclose(resolved.edge_clearance_mm, 0.40, rel_tol=1e-4)
    assert math.isclose(resolved.min_drill_mm, 12 * 0.0254, rel_tol=1e-4)
    assert math.isclose(resolved.min_ring_mm, 5 * 0.0254, rel_tol=1e-4)
    assert resolved.min_angle_deg == 60.0
