"""Full-chain regression tests for KiCad/JLC arc IR metadata, coupling, arc length and rules."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from eprjphys.adapters import load_kicad_board
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.adapters.kicad_pcb import parse_sexpr
from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.patching import AdditivePatch, PatchKind, apply_patches_to_geometry
from eprjphys.pipeline import compute_board_revision_fingerprint, compute_geometry_hash
from eprjphys.solvers.ampacity import screen_board
from eprjphys.solvers.copper_loops import check_loops
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.route_quality import evaluate as evaluate_route_quality


def _arc_sexpr(
    cx: float,
    cy_kicad: float,
    radius: float,
    start_deg: float,
    end_deg: float,
    *,
    width: float = 0.15,
    layer: str = "F.Cu",
    net: str | int = 1,
) -> tuple[str, tuple[float, float]]:
    """Build a KiCad `(arc ...)` S-expression and return ``(sexpr, expected_mid_ir)``."""
    mid_deg = 0.5 * (start_deg + end_deg)

    def _pt(deg: float) -> tuple[float, float]:
        rad = math.radians(deg)
        return (cx + radius * math.cos(rad), cy_kicad + radius * math.sin(rad))

    sx, sy = _pt(start_deg)
    mx, my = _pt(mid_deg)
    ex, ey = _pt(end_deg)
    net_tok = f'"{net}"' if isinstance(net, str) else str(net)
    sexpr = (
        f"(arc (start {sx:.12f} {sy:.12f}) (mid {mx:.12f} {my:.12f}) "
        f"(end {ex:.12f} {ey:.12f}) (width {width:.6f}) (layer \"{layer}\") (net {net_tok}))"
    )
    return sexpr, (mx, 0.0 - my)


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_trace_segment_arc_fields_backward_compat_and_path_length() -> None:
    straight = TraceSegment("SIG", "F.Cu", (0.0, 0.0), (3.0, 4.0), 0.15)
    arc_seg = TraceSegment(
        "SIG",
        "F.Cu",
        (0.0, 0.0),
        (3.0, 4.0),
        0.15,
        editable=False,
        is_arc=True,
        arc_id=7,
        arc_mid_mm=(1.5, 2.5),
        arc_length_mm=5.25,
    )
    assert straight == arc_seg
    assert hash(straight) == hash(arc_seg)
    assert repr(straight) == repr(arc_seg)
    assert straight.is_arc is False
    assert straight.arc_id is None
    assert straight.arc_mid_mm is None
    assert straight.arc_length_mm is None
    assert straight.path_length_mm == pytest.approx(5.0, abs=1e-12)
    assert arc_seg.path_length_mm == pytest.approx(5.25, abs=1e-12)


def test_kicad10_arc_metadata_and_exact_arc_length_small_and_large_radii(tmp_path: Path) -> None:
    a90_sm, mid_90_sm = _arc_sexpr(5.0, 5.0, 0.20, 0.0, 90.0, net="ARC_90_SM")
    a180_sm, mid_180_sm = _arc_sexpr(10.0, 5.0, 0.20, 0.0, 180.0, net="ARC_180_SM")
    a90_lg, mid_90_lg = _arc_sexpr(30.0, 30.0, 20.0, 0.0, 90.0, net="ARC_90_LG")
    a180_lg, mid_180_lg = _arc_sexpr(80.0, 30.0, 20.0, 0.0, 180.0, net="ARC_180_LG")

    pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (net 0 "")
      (net 1 "ARC_90_SM")
      (net 2 "ARC_180_SM")
      (net 3 "ARC_90_LG")
      (net 4 "ARC_180_LG")
      (net 5 "STRAIGHT_NET")
      (net 6 "LEGACY_NO_MID")
      {a90_sm}
      {a180_sm}
      {a90_lg}
      {a180_lg}
      (segment (start 1 1) (end 6 1) (width 0.15) (layer "F.Cu") (net "STRAIGHT_NET"))
      (arc (start 1 2) (end 4 2) (width 0.15) (layer "F.Cu") (net "LEGACY_NO_MID"))
      (gr_rect (start 0 0) (end 120 80) (layer "Edge.Cuts") (width 0.1))
    )
    """
    board = load_kicad_board(_write(tmp_path, "arc_suite.kicad_pcb", pcb_text))

    expected = [
        ("ARC_90_SM", mid_90_sm, 0.20 * math.pi * 0.5),
        ("ARC_180_SM", mid_180_sm, 0.20 * math.pi),
        ("ARC_90_LG", mid_90_lg, 20.0 * math.pi * 0.5),
        ("ARC_180_LG", mid_180_lg, 20.0 * math.pi),
    ]
    arc_ids: set[int] = set()
    for net, exp_mid, exp_len in expected:
        segs = board.traces_on_net(net)
        assert len(segs) >= 2
        assert all(s.editable is False for s in segs)
        assert all(s.is_arc is True for s in segs)
        ids = {s.arc_id for s in segs}
        assert len(ids) == 1
        aid = next(iter(ids))
        assert isinstance(aid, int)
        arc_ids.add(aid)
        for s in segs:
            assert s.arc_mid_mm == pytest.approx(exp_mid, abs=1e-9)
            assert s.arc_length_mm is not None and s.arc_length_mm > 0.0
        total_arc_len = sum(s.path_length_mm for s in segs)
        assert abs(total_arc_len - exp_len) < 1.0e-6
        chord_sum = sum(math.dist(s.start_mm, s.end_mm) for s in segs)
        assert total_arc_len > chord_sum

    assert len(arc_ids) == 4

    # Straight segments remain editable non-arcs.
    (straight,) = board.traces_on_net("STRAIGHT_NET")
    assert straight.editable is True
    assert straight.is_arc is False
    assert straight.arc_id is None
    assert straight.arc_mid_mm is None
    assert straight.arc_length_mm is None
    assert straight.path_length_mm == pytest.approx(5.0, abs=1e-9)

    # Missing `mid` on `(arc ...)` must emit a parse warning rather than silently succeeding.
    assert any("missing 'mid'" in w for w in board.parse_warnings)
    (fallback,) = board.traces_on_net("LEGACY_NO_MID")
    assert fallback.editable is False
    assert fallback.is_arc is True
    assert fallback.arc_mid_mm is None
    assert fallback.path_length_mm == pytest.approx(3.0, abs=1e-9)


def _build_concentric_diff_arc_kicad(
    *,
    r_inner: float = 0.50,
    r_outer: float = 0.85,
    width: float = 0.15,
    straight_len: float = 4.0,
) -> str:
    """Synthetic KiCad 10 board with a differential pair turning a 90° concentric arc corner."""
    # Center of concentric 90° corner in KiCad Y-down coords at (cx, cy).
    cx = 10.0
    cy = 10.0 + r_outer + straight_len
    # Inner arc: (cx, cy - r_inner) -> (cx + r_inner, cy) via -45 deg (Y-down).
    inner_arc, _ = _arc_sexpr(cx, cy, r_inner, -90.0, 0.0, width=width, net="LANE_P")
    outer_arc, _ = _arc_sexpr(cx, cy, r_outer, -90.0, 0.0, width=width, net="LANE_N")

    x_left = cx - straight_len
    y_p_in = cy - r_inner
    y_n_in = cy - r_outer
    x_p_out = cx + r_inner
    x_n_out = cx + r_outer
    y_bot = cy + straight_len

    return f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" power)
        (2 "In2.Cu" power)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (setup
        (stackup
          (layer "F.Cu" (type "copper") (thickness 0.035))
          (layer "dielectric 1" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.4))
          (layer "In1.Cu" (type "copper") (thickness 0.0175))
          (layer "dielectric 2" (type "core") (thickness 1.065) (material "FR4") (epsilon_r 4.6))
          (layer "In2.Cu" (type "copper") (thickness 0.0175))
          (layer "dielectric 3" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.4))
          (layer "B.Cu" (type "copper") (thickness 0.035))
        )
      )
      (net 0 "")
      (net 1 "LANE_P")
      (net 2 "LANE_N")
      (net 3 "GND")
      (footprint "Pkg:TX" (layer "F.Cu") (at {x_left:.6f} {0.5 * (y_p_in + y_n_in):.6f})
        (property "Reference" "U1")
        (property "Value" "TX_DRV")
        (pad "1" smd rect (at 0 {y_p_in - 0.5 * (y_p_in + y_n_in):.6f}) (size 0.25 0.25)
          (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 {y_n_in - 0.5 * (y_p_in + y_n_in):.6f}) (size 0.25 0.25)
          (layers "F.Cu") (net 2 "LANE_N"))
      )
      (footprint "Pkg:RX" (layer "F.Cu") (at {0.5 * (x_p_out + x_n_out):.6f} {y_bot:.6f})
        (property "Reference" "U2")
        (property "Value" "RX_RCV")
        (pad "1" smd rect (at {x_p_out - 0.5 * (x_p_out + x_n_out):.6f} 0) (size 0.25 0.25)
          (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at {x_n_out - 0.5 * (x_p_out + x_n_out):.6f} 0) (size 0.25 0.25)
          (layers "F.Cu") (net 2 "LANE_N"))
      )
      (segment (start {x_left:.6f} {y_p_in:.6f}) (end {cx:.6f} {y_p_in:.6f})
        (width {width:.6f}) (layer "F.Cu") (net "LANE_P"))
      {inner_arc}
      (segment (start {x_p_out:.6f} {cy:.6f}) (end {x_p_out:.6f} {y_bot:.6f})
        (width {width:.6f}) (layer "F.Cu") (net "LANE_P"))
      (segment (start {x_left:.6f} {y_n_in:.6f}) (end {cx:.6f} {y_n_in:.6f})
        (width {width:.6f}) (layer "F.Cu") (net "LANE_N"))
      {outer_arc}
      (segment (start {x_n_out:.6f} {cy:.6f}) (end {x_n_out:.6f} {y_bot:.6f})
        (width {width:.6f}) (layer "F.Cu") (net "LANE_N"))
      (zone (net 3) (net_name "GND") (layer "In1.Cu") (name "GND_REF")
        (polygon (pts (xy 0 0) (xy 60 0) (xy 60 60) (xy 0 60)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 0.5 0.5) (xy 59.5 0.5) (xy 59.5 59.5) (xy 0.5 59.5)))
      )
      (gr_rect (start 0 0) (end 60 60) (layer "Edge.Cuts") (width 0.1))
    )
    """


@pytest.mark.parametrize(
    ("r_inner", "r_outer"),
    [
        (0.50, 0.85),  # small/medium radius, different chord counts (13 vs 17)
        (20.0, 20.35),  # large radius, both hit 64-chord tessellation cap
    ],
)
def test_concentric_diff_arc_corner_coupled_without_separation_false_positive(
    tmp_path: Path, r_inner: float, r_outer: float
) -> None:
    width = 0.15
    straight_len = 4.0
    gap = r_outer - r_inner - width  # 0.20 mm
    pcb_path = _write(
        tmp_path,
        f"concentric_{r_inner:.2f}.kicad_pcb",
        _build_concentric_diff_arc_kicad(
            r_inner=r_inner, r_outer=r_outer, width=width, straight_len=straight_len
        ),
    )
    board = load_kicad_board(pcb_path)
    report = evaluate_route_quality(LayoutContext(board), unpaired=0.1, gap=gap)

    (pair,) = report["pairs"]
    assert pair["nets"] == ["LANE_P", "LANE_N"]
    assert "separation" not in pair["issues"]
    assert pair["hard_issues"] == []
    assert all(leg["longest_uncoupled_mm"] < 0.1 for leg in pair["legs"])

    trunks = {row["net"]: row for row in report["trunks"]}
    exp_p = 2.0 * straight_len + r_inner * math.pi * 0.5
    exp_n = 2.0 * straight_len + r_outer * math.pi * 0.5
    assert trunks["LANE_P"]["length_mm"] == pytest.approx(exp_p, abs=1e-5)
    assert trunks["LANE_N"]["length_mm"] == pytest.approx(exp_n, abs=1e-5)
    assert pair["skew_mm"] == pytest.approx(exp_n - exp_p, abs=1e-5)

    # Impedance scanner also uses exact arc length and sees high coupling across the arc corner.
    imp = scan_board_impedance(board, nets=["LANE_P", "LANE_N"], detect_cpwg=False)
    se = {c.net: c for c in imp.single_ended_checks}
    assert se["LANE_P"].length_mm == pytest.approx(exp_p, abs=1e-5)
    assert se["LANE_N"].length_mm == pytest.approx(exp_n, abs=1e-5)
    (dp,) = imp.diff_pair_checks
    assert dp.coupled_ratio > 0.95


def test_non_concentric_separated_arc_still_triggers_separation(tmp_path: Path) -> None:
    """Ensure radial arc coupling does not mask a genuinely separated differential arc."""
    pcb_path = _write(
        tmp_path,
        "separated_arc.kicad_pcb",
        _build_concentric_diff_arc_kicad(r_inner=0.50, r_outer=1.50, width=0.15, straight_len=4.0),
    )
    board = load_kicad_board(pcb_path)
    # Require target edge gap 0.20 mm; actual radial edge gap is 0.85 mm.
    report = evaluate_route_quality(LayoutContext(board), unpaired=0.3, gap=0.20)
    (pair,) = report["pairs"]
    assert "separation" in pair["issues"]
    assert "separation" in pair["hard_issues"]
    assert any(leg["longest_uncoupled_mm"] > 0.5 for leg in pair["legs"])


def test_copper_loops_layout_copper_and_ampacity_on_arc_board(tmp_path: Path) -> None:
    arc_pwr, _ = _arc_sexpr(10.0, 10.0, 2.0, -90.0, 90.0, width=0.80, net="PWR_BUS")
    arc_sig, _ = _arc_sexpr(20.0, 10.0, 0.25, 0.0, 90.0, width=0.15, net="SIG_ARC")

    pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (setup
        (stackup
          (layer "F.Cu" (type "copper") (thickness 0.035))
          (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
          (layer "B.Cu" (type "copper") (thickness 0.035))
        )
      )
      (net 0 "")
      (net 1 "PWR_BUS")
      (net 2 "SIG_ARC")
      (footprint "Pkg:Term" (layer "F.Cu") (at 4 8)
        (property "Reference" "J1")
        (property "Value" "IN")
        (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "PWR_BUS"))
      )
      (footprint "Pkg:Term" (layer "F.Cu") (at 4 12)
        (property "Reference" "J2")
        (property "Value" "OUT")
        (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "PWR_BUS"))
      )
      (footprint "Pkg:Chip" (layer "F.Cu") (at 20.25 10.0)
        (property "Reference" "U1")
        (property "Value" "IC")
        (pad "1" smd rect (at 0 0) (size 0.3 0.3) (layers "F.Cu") (net 2 "SIG_ARC"))
      )
      (footprint "Pkg:Chip" (layer "F.Cu") (at 20.0 10.25)
        (property "Reference" "U2")
        (property "Value" "IC")
        (pad "1" smd rect (at 0 0) (size 0.3 0.3) (layers "F.Cu") (net 2 "SIG_ARC"))
      )
      (segment (start 4 8) (end 10 8) (width 0.80) (layer "F.Cu") (net "PWR_BUS"))
      {arc_pwr}
      (segment (start 10 12) (end 4 12) (width 0.80) (layer "F.Cu") (net "PWR_BUS"))
      {arc_sig}
      (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
    )
    """
    pcb_path = _write(tmp_path, "arc_solvers.kicad_pcb", pcb_text)
    board = load_kicad_board(pcb_path)
    root = next(n for n in parse_sexpr(pcb_text) if isinstance(n, list) and n[0] == "kicad_pcb")

    # 1. copper_loops: open arc routes produce zero false loops and zero unknowns.
    loops = check_loops(board, root)
    assert loops["findings"] == []
    assert loops["unknown"] == []

    # 2. layout_copper.CopperAtlas.route_exact: continuous copper across both arcs.
    atlas = CopperAtlas(board, layout_pads(board))
    pads = {f"{p.refdes}.{p.pin}": p for p in board.pads}
    assert atlas.route_exact(pads["J1.1"], pads["J2.1"]) is not None
    assert atlas.route_exact(pads["U1.1"], pads["U2.1"]) is not None

    # 3. ampacity: power arc corridor stays continuous at nominal 0.80 mm width.
    amp = screen_board(board, paths=[("J1.1", "J2.1", 1.0)])
    (path_row,) = amp["paths"]
    assert path_row["status"] == "pass"
    assert path_row["width_mm"] == pytest.approx(0.80, abs=0.05)
    assert path_row["capacity_a"] > 1.0


def test_kicad_pro_design_rules_loaded_without_hardcoded_overrides(tmp_path: Path) -> None:
    pcb_text = """(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
      (net 0 "")
      (net 1 "SIG")
      (segment (start 0 0) (end 5 0) (width 0.10) (layer "F.Cu") (net "SIG"))
    )
    """
    pcb_path = _write(tmp_path, "rules_demo.kicad_pcb", pcb_text)

    # Full rules + Default netclass: rules min_* must take precedence over Default class values.
    pro_path = pcb_path.with_suffix(".kicad_pro")
    pro_path.write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": {
                            "min_track_width": 0.10,
                            "min_clearance": 0.10,
                            "min_via_diameter": 0.40,
                            "min_copper_edge_clearance": 0.30,
                            "min_through_hole_diameter": 0.20,
                        }
                    }
                },
                "net_settings": {
                    "classes": [
                        {
                            "name": "Default",
                            "clearance": 0.20,
                            "track_width": 0.25,
                            "via_diameter": 0.60,
                            "via_drill": 0.30,
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    board = load_kicad_board(pcb_path)
    rules = board.design_rules
    assert rules is not None
    assert rules.source == "kicad_pro"
    assert rules.min_trace_width_mm == pytest.approx(0.10)
    assert rules.min_clearance_mm == pytest.approx(0.10)
    assert rules.default_trace_width_mm == pytest.approx(0.25)
    assert rules.min_via_pad_mm == pytest.approx(0.40)
    assert rules.default_via_pad_mm == pytest.approx(0.60)
    assert rules.edge_clearance_mm == pytest.approx(0.30)
    assert rules.min_via_drill_mm == pytest.approx(0.20)
    assert rules.default_via_drill_mm == pytest.approx(0.30)
    # Missing fields must remain None (never hardcoded).
    assert rules.hole_clearance_mm is None
    assert rules.min_annular_ring_mm is None
    assert rules.solder_mask_expansion_mm is None
    assert rules.via_solder_mask_expansion_mm is None
    assert rules.min_track_angle_deg is None
    assert rules.track_to_track_mm is None

    # Minimal .kicad_pro with only min_track_width and min_clearance.
    pro_path.write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": {"min_track_width": 0.10, "min_clearance": 0.10}
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    minimal = load_kicad_board(pcb_path)
    assert minimal.design_rules is not None
    assert minimal.design_rules.min_trace_width_mm == pytest.approx(0.10)
    assert minimal.design_rules.min_clearance_mm == pytest.approx(0.10)
    assert minimal.design_rules.min_via_pad_mm is None
    assert minimal.design_rules.min_via_drill_mm is None
    assert minimal.design_rules.edge_clearance_mm is None

    # Zero-sentinel in rules falls back to Default netclass clearance.
    pro_path.write_text(
        json.dumps(
            {
                "board": {"design_settings": {"rules": {"min_clearance": 0.0}}},
                "net_settings": {"classes": [{"name": "Default", "clearance": 0.12}]},
            }
        ),
        encoding="utf-8",
    )
    fallback = load_kicad_board(pcb_path)
    assert fallback.design_rules is not None
    assert fallback.design_rules.min_clearance_mm == pytest.approx(0.12)
    assert fallback.design_rules.min_trace_width_mm is None

    # Empty project keeps board.design_rules as None.
    pro_path.write_text("{}", encoding="utf-8")
    empty = load_kicad_board(pcb_path)
    assert empty.design_rules is None


def test_jlc_arc_virtual_apply_and_pipeline_fingerprint(tmp_path: Path) -> None:
    # 1. JLC ARC record populates arc metadata and exact arc length.
    # Start (0, 0), End (20, 0) mm in mil, +180 deg CCW -> R = 10.0 mm, mid (10, -10).
    end_mil = 20.0 / 0.0254
    width_mil = 0.20 / 0.0254
    epcb2 = (
        '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n'
        '{"type":"LAYER","id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP",'
        '"layerName":"TopLayer","use":true}|\n'
        '{"type":"LAYER","id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM",'
        '"layerName":"BottomLayer","use":true}|\n'
        f'{{"type":"ARC","id":"a1"}}||{{"layerId":1,"netName":"SIG_JLC","startX":0,"startY":0,'
        f'"endX":{end_mil:.10f},"endY":0,"angle":180,"width":{width_mil:.10f}}}|\n'
    )
    jlc_board = load_jlc_board(_write(tmp_path, "arc_demo.epcb2", epcb2))
    jlc_arcs = jlc_board.traces_on_net("SIG_JLC")
    assert len(jlc_arcs) >= 2
    assert all(t.editable is False and t.is_arc is True and t.arc_id == 1 for t in jlc_arcs)
    assert all(t.arc_mid_mm == pytest.approx((10.0, -10.0), abs=1e-6) for t in jlc_arcs)
    assert sum(t.path_length_mm for t in jlc_arcs) == pytest.approx(10.0 * math.pi, abs=1e-6)

    # 2. virtual_apply meander keeps lines_mm is_arc=False and marks arcs_mm is_arc=True,
    # allocating a fresh arc_id that never collides with pre-existing arcs on the board.
    existing_arc = TraceSegment(
        "OTHER",
        "F.Cu",
        (0.0, 5.0),
        (1.0, 5.0),
        0.15,
        editable=False,
        is_arc=True,
        arc_id=4,
        arc_mid_mm=(0.5, 5.5),
        arc_length_mm=1.2,
    )
    base = BoardGeometry(
        name="meander_arc_meta",
        stackup=[StackupLayer("F.Cu", 1, "copper", oz_to_m(1.0)),
                 StackupLayer("Core", 2, "dielectric", mm_to_m(1.5)),
                 StackupLayer("B.Cu", 3, "copper", oz_to_m(1.0))],
        traces=[
            existing_arc,
            TraceSegment("NET_A", "F.Cu", (0.0, 0.0), (10.0, 0.0), 0.15),
        ],
    )
    patch = AdditivePatch(
        "m1",
        PatchKind.MEANDER_TRACE,
        "NET_A",
        "F.Cu",
        params={
            "arc_segments": 8,
            "meander_edits": [
                {
                    "original_mm": [0.0, 0.0, 10.0, 0.0, 0.15],
                    "lines_mm": [[0.0, 0.0, 4.0, 0.0, 0.15], [6.0, 0.0, 10.0, 0.0, 0.15]],
                    "arcs_mm": [[4.0, 0.0, 6.0, 0.0, -180.0, 0.15]],
                }
            ],
        },
    )
    patched, summary = apply_patches_to_geometry(base, [patch])
    assert summary.applied_patch_ids == ("m1",)
    net_a = patched.traces_on_net("NET_A")
    line_segs = [t for t in net_a if not t.is_arc]
    arc_segs = [t for t in net_a if t.is_arc]
    assert len(line_segs) == 2
    assert all(
        t.arc_id is None and t.arc_mid_mm is None and t.arc_length_mm is None
        for t in line_segs
    )
    assert len(arc_segs) == 8
    assert {t.arc_id for t in arc_segs} == {5}
    assert all(t.editable is False for t in arc_segs)
    assert all(t.arc_mid_mm == pytest.approx((5.0, 1.0), abs=1e-6) for t in arc_segs)
    assert sum(t.path_length_mm for t in arc_segs) == pytest.approx(math.pi, abs=1e-6)

    # 3. pipeline fingerprint and geometry hash change when toggling straight <-> arc.
    as_straight = replace(
        patched,
        traces=[
            replace(t, is_arc=False, arc_id=None, arc_mid_mm=None, arc_length_mm=None)
            for t in patched.traces
        ],
    )
    assert compute_board_revision_fingerprint(patched) != compute_board_revision_fingerprint(
        as_straight
    )
    assert compute_geometry_hash(patched) != compute_geometry_hash(as_straight)
