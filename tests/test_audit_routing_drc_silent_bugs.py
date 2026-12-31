"""Regression tests for silent geometric, DRC, routing, meander, and virtual-apply bugs."""

from __future__ import annotations

import math
import threading
from dataclasses import replace

import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.schematic_ir import Mesh3DSnapshot
from eprjphys.patching.anchor_router import (
    AnchorNode,
    AnchorRouteConfig,
    SpanConstraint,
    SpanSpec,
    plan_anchor_routes,
)
from eprjphys.patching.copper_routes import widen_patch
from eprjphys.patching.corridor import Scene
from eprjphys.patching.generator import PatchConstraints, verify_patch_clearance
from eprjphys.patching.meander_planner import MeanderConfig, _measure_pair_delay_ps, plan_meander
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.stitch_planner import _Placement, plan_pour_stitching
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.collision_3d import run_collision_3d
from eprjphys.solvers.copper_dfm import run_copper_dfm
from eprjphys.solvers.diff_geometry_rules import evaluate_diff_geometry_rules
from eprjphys.solvers.padcheck_2d import run_padcheck
from eprjphys.solvers.stitch_coverage import CopperScene, measure_pour_stitch_coverage


def _stack4() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 1, "copper", 0.035e-3),
        StackupLayer("D1", 2, "dielectric", 0.09e-3, permittivity=4.2),
        StackupLayer("Inner1", 3, "copper", 0.035e-3),
        StackupLayer("D2", 4, "dielectric", 1.0e-3, permittivity=4.2),
        StackupLayer("BottomLayer", 5, "copper", 0.035e-3),
    ]


# ---------------------------------------------------------------------------
# Bug 1: CopperPolygon included in D001 / D003 (copper_dfm) & padcheck_2d
#        + blind/buried via explicit start_layer..end_layer scoping
# ---------------------------------------------------------------------------


def test_copper_dfm_and_padcheck_detect_copper_polygon_shorts_and_edge_overhang() -> None:
    board = BoardGeometry(
        name="poly_short_and_overhang",
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=_stack4(),
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        components=[Component("U1", "c1", "TopLayer", 10.0, 10.0)],
        pads=[Pad("U1", "1", "GND", "TopLayer", 10.0, 10.0, 1.0, 1.0)],
        traces=[TraceSegment("GND", "TopLayer", (5.0, 10.0), (10.0, 10.0), 0.4)],
        polygons=[
            # Direct diff-net short across GND pad/trace AND 5 mm outside left board outline
            CopperPolygon(
                "VCC", "TopLayer", ((-5.0, 9.0), (12.0, 9.0), (12.0, 11.0), (-5.0, 11.0))
            ),
            CopperPolygon(
                "GND", "BottomLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 19.0), (1.0, 19.0))
            ),
        ],
        design_rules=BoardDesignRules(min_clearance_mm=0.2, edge_clearance_mm=0.3),
    )

    dfm = run_copper_dfm(board)
    dfm_codes = {f["code"] for f in dfm["findings"] if f["severity"] == "error"}
    assert "D001" in dfm_codes
    assert "D003" in dfm_codes
    assert dfm["verdict"] == "fail"
    assert dfm["summary"]["score"] < 100

    pc = run_padcheck(board)
    pc_codes = {f["code"] for f in pc["findings"] if f["severity"] == "error"}
    assert "SHORT" in pc_codes
    assert "EDGE" in pc_codes
    assert pc["verdict"] == "fail"


def test_blind_via_with_explicit_partial_layer_span_does_not_collide_opposite_side_pad() -> None:
    board = BoardGeometry(
        name="blind_via_span",
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=_stack4(),
        nets={"SIG": NetInfo("SIG"), "GND": NetInfo("GND", is_ground=True)},
        components=[Component("U_BOT", "c1", "BottomLayer", 10.0, 10.0)],
        pads=[Pad("U_BOT", "1", "GND", "BottomLayer", 10.0, 10.0, 1.2, 1.2)],
        # Blind via spanning TopLayer -> Inner1 only (even with default hole_type="through")
        vias=[
            Via(
                "SIG",
                10.0,
                10.0,
                drill_mm=0.30,
                pad_mm=0.60,
                start_layer="TopLayer",
                end_layer="Inner1",
            )
        ],
        polygons=[CopperPolygon("GND", "Inner1", ((1.0, 1.0), (5.0, 1.0), (5.0, 5.0), (1.0, 5.0)))],
    )
    dfm = run_copper_dfm(board)
    assert "D001" not in {f["code"] for f in dfm["findings"]}
    pc = run_padcheck(board)
    assert "PAD_VIA" not in {f["code"] for f in pc["findings"]}
    assert "HOLE_PAD" not in {f["code"] for f in pc["findings"]}


# ---------------------------------------------------------------------------
# Bug 2: Curved differential pair arc_length_mm skew sign (lengthens SHORTER net)
# ---------------------------------------------------------------------------


def test_curved_differential_pair_meander_lengthens_shorter_net_not_longer_arc_net() -> None:
    # HDMI_D0_P has two 90-deg R=3mm arcs (true arc len = 2 * 1.5*pi = 9.42478 mm, chord = 8.48528
    # mm)
    # + 24.0 mm straight = 33.42478 mm (LONGER!)
    # HDMI_D0_N has polygonal straight segments totaling 33.00000 mm (SHORTER by 0.42478 mm!)
    dy_n = math.sqrt(4.5**2 - 3.0**2)
    traces = [
        TraceSegment(
            "HDMI_D0_P",
            "TopLayer",
            (0.0, 0.3),
            (3.0, 3.3),
            0.15,
            editable=False,
            is_arc=True,
            arc_id=1,
            arc_length_mm=1.5 * math.pi,
        ),
        TraceSegment(
            "HDMI_D0_P",
            "TopLayer",
            (3.0, 3.3),
            (6.0, 0.3),
            0.15,
            editable=False,
            is_arc=True,
            arc_id=1,
            arc_length_mm=1.5 * math.pi,
        ),
        TraceSegment("HDMI_D0_P", "TopLayer", (6.0, 0.3), (30.0, 0.3), 0.15),
        TraceSegment("HDMI_D0_N", "TopLayer", (0.0, -0.3), (3.0, -0.3 - dy_n), 0.15),
        TraceSegment("HDMI_D0_N", "TopLayer", (3.0, -0.3 - dy_n), (6.0, -0.3), 0.15),
        TraceSegment("HDMI_D0_N", "TopLayer", (6.0, -0.3), (30.0, -0.3), 0.15),
    ]
    board = BoardGeometry(
        name="arc_skew_polarity",
        outline=BoardOutline(((-5.0, -15.0), (45.0, -15.0), (45.0, 15.0), (-5.0, 15.0))),
        stackup=_stack4(),
        nets={
            "HDMI_D0_P": NetInfo("HDMI_D0_P"),
            "HDMI_D0_N": NetInfo("HDMI_D0_N"),
            "GND": NetInfo("GND", is_ground=True),
        },
        components=[
            Component("U1", "c1", "TopLayer", 0.0, 0.0, value="IC"),
            Component("U2", "c2", "TopLayer", 30.0, 0.0, value="IC"),
        ],
        pads=[
            Pad("U1", "1", "HDMI_D0_P", "TopLayer", 0.0, 0.3, 0.3, 0.3),
            Pad("U1", "2", "HDMI_D0_N", "TopLayer", 0.0, -0.3, 0.3, 0.3),
            Pad("U2", "1", "HDMI_D0_P", "TopLayer", 30.0, 0.3, 0.3, 0.3),
            Pad("U2", "2", "HDMI_D0_N", "TopLayer", 30.0, -0.3, 0.3, 0.3),
        ],
        traces=traces,
        polygons=[
            CopperPolygon(
                "GND", "Inner1", ((-5.0, -15.0), (45.0, -15.0), (45.0, 15.0), (-5.0, 15.0))
            )
        ],
    )

    d_pos, d_neg, skew = _measure_pair_delay_ps(board, "HDMI_D0_P", "HDMI_D0_N")
    assert d_pos > d_neg
    assert skew < 0.0  # neg - pos < 0 because P is physically longer!

    plan = plan_meander(board, MeanderConfig(target_skew_ps=0.1))
    assert len(plan.patches) == 1
    assert plan.patches[0].net == "HDMI_D0_N"

    patched, _ = apply_patches_to_geometry(board, plan.patches)
    p_after = sum(t.path_length_mm for t in patched.traces if t.net == "HDMI_D0_P")
    n_after = sum(t.path_length_mm for t in patched.traces if t.net == "HDMI_D0_N")
    assert abs(p_after - n_after) < 0.02


# ---------------------------------------------------------------------------
# Bug 3: virtual_apply & CopperScene.after_stitch repour foreign polygon cutouts
# ---------------------------------------------------------------------------


def test_virtual_apply_and_after_stitch_repour_foreign_vias_exposing_severed_gnd_neck() -> None:
    gnd_dumbbell = Polygon(
        [
            (1, 1),
            (9, 1),
            (9, 4.7),
            (11, 4.7),
            (11, 1),
            (19, 1),
            (19, 9),
            (11, 9),
            (11, 5.3),
            (9, 5.3),
            (9, 9),
            (1, 9),
        ]
    )
    board = BoardGeometry(
        name="va_severed_gnd_neck",
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0))),
        stackup=_stack4(),
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U1", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "GND", "TopLayer", 2.0, 5.0, 1.0, 1.0),
            Pad("U1", "1", "GND", "TopLayer", 18.0, 5.0, 1.0, 1.0),
        ],
        vias=[Via("GND", 3.0, 5.0, 0.3, 0.6, "TopLayer", "BottomLayer")],
        pours=[
            PourRegion("pr_top", "GND", "TopLayer", tuple(gnd_dumbbell.exterior.coords)),
            PourRegion(
                "pr_bot", "GND", "BottomLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))
            ),
        ],
        polygons=[
            CopperPolygon("GND", "TopLayer", tuple(gnd_dumbbell.exterior.coords)),
            CopperPolygon("GND", "BottomLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))),
        ],
        design_rules=BoardDesignRules(min_clearance_mm=0.20),
    )

    # Adding a VCC via (pad=0.60, clearance=0.20 -> antipad dia=1.00 mm) at (10.0, 5.0)
    # physically severs the 0.60 mm TopLayer GND neck (y in [4.7, 5.3]).
    vcc_via_patch = AdditivePatch(
        patch_id="p_cvia_sever",
        kind=PatchKind.ADD_CURRENT_VIA,
        net="VCC",
        layer="TopLayer->BottomLayer",
        params={
            "x_mm": 10.0,
            "y_mm": 5.0,
            "drill_mm": 0.30,
            "pad_mm": 0.60,
            "start_layer": "TopLayer",
            "end_layer": "BottomLayer",
        },
    )
    patched, summary = apply_patches_to_geometry(board, [vcc_via_patch])
    assert summary.applied_patch_ids == ("p_cvia_sever",)

    # 1. GND polygons must have zero overlap with the added VCC via copper
    via_pad = Point(10.0, 5.0).buffer(0.30)
    for cp in patched.polygons:
        if cp.net == "GND" and cp.layer == "TopLayer":
            g = Polygon(cp.exterior_mm, cp.holes_mm)
            assert g.intersection(via_pad).area < 1.0e-6

    # 2. Re-running copper_dfm on the virtually patched board MUST catch D004 open-circuit on GND!
    def gnd_open(b):
        return any(
            f["code"] == "D004" and "GND" in f["nets"] for f in run_copper_dfm(b)["findings"]
        )

    assert not gnd_open(board)
    assert gnd_open(patched)

    # 3. CopperScene.after_stitch incremental update must match a fresh CopperScene rebuild
    cs0 = CopperScene(board, pixel_mm=0.20)
    b_appended = replace(
        board,
        vias=(*board.vias, Via("VCC", 10.0, 5.0, 0.30, 0.60, "TopLayer", "BottomLayer")),
    )
    before_mask = cs0.mask(("GND", "TopLayer")).copy()
    cs_inc = cs0.after_stitch(b_appended)
    cs_fresh = CopperScene(b_appended, pixel_mm=0.20)
    assert cs_inc.fill["GND", "TopLayer"].area == pytest.approx(
        cs_fresh.fill["GND", "TopLayer"].area, rel=1e-4
    )
    cov_inc = next(
        r for r in measure_pour_stitch_coverage(b_appended, scene=cs_inc) if r.layer == "TopLayer"
    )
    cov_fresh = next(
        r for r in measure_pour_stitch_coverage(b_appended, scene=cs_fresh) if r.layer == "TopLayer"
    )
    np.testing.assert_array_equal(cov_inc.fill_mask, cov_fresh.fill_mask)
    np.testing.assert_array_equal(cov_inc.uncovered, cov_fresh.uncovered)
    np.testing.assert_array_equal(before_mask, cs0.mask(("GND", "TopLayer")))
    assert cov_inc.uncovered_mm2 == pytest.approx(cov_fresh.uncovered_mm2)
    assert cov_inc.uncovered[cs_inc.grid.rc(18.0, 5.0)]
    assert cov_inc.uncovered_mm2 > 50.0


# ---------------------------------------------------------------------------
# Bug 4: Rotated 45-deg Rectangular Pad OBB vs AABB + Thread-Safe Caches
# ---------------------------------------------------------------------------


def test_rotated_45deg_pad_uses_true_obb_for_clearance_landing_and_si_rules() -> None:
    c45 = math.sqrt(0.5)
    hw_l, hh_l = 1.2, 0.25
    local_corners = [(-hw_l, -hh_l), (hw_l, -hh_l), (hw_l, hh_l), (-hw_l, hh_l)]
    rot_pts = tuple((x * c45 - y * c45, x * c45 + y * c45) for x, y in local_corners)
    obb_poly = Polygon(rot_pts)
    bx0, by0, bx1, by1 = obb_poly.bounds

    rot_pad = Pad(
        refdes="U1",
        pin="1",
        net="SIG_A",
        layer="TopLayer",
        x_mm=0.0,
        y_mm=0.0,
        width_mm=bx1 - bx0,
        height_mm=by1 - by0,
        copper_polygons=(CopperPolygon("SIG_A", "TopLayer", rot_pts),),
    )
    outline = BoardOutline(((-10.0, -10.0), (30.0, -10.0), (30.0, 20.0), (-10.0, 20.0)))
    board = BoardGeometry(
        name="rot45_obb",
        outline=outline,
        stackup=_stack4(),
        nets={
            "SIG_A": NetInfo("SIG_A"),
            "GND": NetInfo("GND", is_ground=True),
            "USB_DP": NetInfo("USB_DP", is_high_speed=True),
        },
        components=[Component("U1", "c1", "TopLayer", 0.0, 0.0, angle_deg=45.0)],
        pads=[rot_pad],
        traces=[TraceSegment("USB_DP", "TopLayer", (-2.7, -4.0), (4.0, 2.7), 0.15)],
        polygons=[
            CopperPolygon("GND", "TopLayer", ((-5.0, 0.6), (-0.6, 0.6), (-0.6, 5.0), (-5.0, 5.0))),
            CopperPolygon(
                "GND", "BottomLayer", ((-5.0, -5.0), (5.0, -5.0), (5.0, 5.0), (-5.0, 5.0))
            ),
        ],
    )

    # 1) Legal GND stitching via at (-0.85, 0.85) has 0.6521 mm true OBB clearance (>= 0.15 mm)
    legal_via = AdditivePatch(
        patch_id="v_legal",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="GND",
        layer="TopLayer",
        params={
            "x_mm": -0.85,
            "y_mm": 0.85,
            "drill_mm": 0.30,
            "pad_mm": 0.60,
            "start_layer": "TopLayer",
            "end_layer": "BottomLayer",
        },
    )
    assert obb_poly.distance(Point(-0.85, 0.85).buffer(0.30)) > 0.60
    assert verify_patch_clearance(board, legal_via, PatchConstraints(clearance_mm=0.15)) == (
        True,
        "ok",
    )

    # A parallel trace on the via side of the pad really does obstruct it.
    colliding = replace(
        board, traces=[TraceSegment("USB_DP", "TopLayer", (-4.0, -2.7), (2.7, 4.0), 0.15)]
    )
    assert verify_patch_clearance(colliding, legal_via, PatchConstraints(clearance_mm=0.15)) == (
        False,
        "foreign_copper_clearance:TopLayer",
    )

    # 2) Floating thermal via on SIG_A at (-0.85, 0.85) (0.952 mm away from TopLayer pad!) MUST be
    # rejected
    board_float = BoardGeometry(
        name="rot45_float",
        outline=outline,
        stackup=_stack4(),
        nets={"SIG_A": NetInfo("SIG_A")},
        components=[Component("U1", "c1", "TopLayer", 0.0, 0.0, angle_deg=45.0)],
        pads=[rot_pad],
        polygons=[
            CopperPolygon(
                "SIG_A", "BottomLayer", ((-2.0, -2.0), (2.0, -2.0), (2.0, 2.0), (-2.0, 2.0))
            )
        ],
    )
    floating_tvia = AdditivePatch(
        patch_id="v_float",
        kind=PatchKind.ADD_THERMAL_VIA,
        net="SIG_A",
        layer="TopLayer",
        params={
            "x_mm": -0.85,
            "y_mm": 0.85,
            "drill_mm": 0.30,
            "pad_mm": 0.60,
            "start_layer": "TopLayer",
            "end_layer": "BottomLayer",
        },
    )
    ok_float, reason_float = verify_patch_clearance(
        board_float, floating_tvia, PatchConstraints(clearance_mm=0.15)
    )
    assert not ok_float
    assert "no_same_net_copper" in reason_float

    # 3) USB_DP passing 0.594 mm clear of the 45-deg pad must NOT trigger SI_RETURN_GROUND_CROWDING
    dgr = evaluate_diff_geometry_rules(board)
    assert "SI_RETURN_GROUND_CROWDING" not in {f.rule_id for f in dgr.findings}

    # This is a live rule, not merely an absent finding from an unclassified net.
    close = replace(
        board, traces=[TraceSegment("USB_DP", "TopLayer", (-2.0, -1.6), (2.0, 2.4), 0.15)]
    )
    assert "SI_RETURN_GROUND_CROWDING" in {
        f.rule_id for f in evaluate_diff_geometry_rules(close).findings
    }

    # A broad land on the opposite face cannot create contact/crowding on TopLayer.
    other_copper = CopperPolygon(
        "SIG_A", "BottomLayer", ((-1.5, -1.5), (1.5, -1.5), (1.5, 1.5), (-1.5, 1.5))
    )
    plated = replace(
        rot_pad,
        layer="Multi-Layer",
        drill_mm=0.2,
        copper_polygons=(*rot_pad.copper_polygons, other_copper),
    )
    asym = replace(board_float, pads=[plated])
    assert verify_patch_clearance(asym, floating_tvia, PatchConstraints(clearance_mm=0.15)) == (
        False,
        "no_same_net_copper:TopLayer",
    )
    assert "SI_RETURN_GROUND_CROWDING" not in {
        f.rule_id for f in evaluate_diff_geometry_rules(replace(board, pads=[plated])).findings
    }

    # A 1.0 mm trace along the pad axis overhangs its actual 0.5 mm width.
    wide = replace(board, traces=[TraceSegment("SIG_A", "TopLayer", (0, 0), (3, 3), 1.0)])
    (finding,) = evaluate_diff_geometry_rules(wide, rules=["SI_PAD_BLOAT_WITHOUT_TAPER"]).findings
    assert finding.limit == pytest.approx(1.25 * 0.5)

    # 4) Concurrent spatial-index cache access on >=512-element board is thread-safe
    dense_traces = [
        TraceSegment(
            "GND", "BottomLayer", (float(i) * 0.02, -8.0), (float(i) * 0.02 + 0.01, -7.5), 0.1
        )
        for i in range(520)
    ]
    dense_board = replace(board, traces=[*board.traces, *dense_traces])
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(8):
                assert verify_patch_clearance(
                    dense_board, legal_via, PatchConstraints(clearance_mm=0.15)
                ) == (True, "ok")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors


# ---------------------------------------------------------------------------
# Bug 5 & Bug 9: anchor_router single-ended 1x clearance & multi-span P/N polarity continuity
# ---------------------------------------------------------------------------


def test_anchor_router_single_ended_enforces_exact_1x_clearance_and_multi_span_diff_polarity() -> (
    None
):
    # 5) Single-ended 0.20 mm trace with 0.15 mm clearance through a 0.60 mm throat (0.50 mm needed)
    b_se = BoardGeometry(
        name="se_1x_clearance",
        outline=BoardOutline(((0.0, -10.0), (20.0, -10.0), (20.0, 10.0), (0.0, 10.0))),
        stackup=_stack4(),
        nets={"SIG": NetInfo("SIG"), "OBS1": NetInfo("OBS1"), "OBS2": NetInfo("OBS2")},
        components=[
            Component("U1", "c1", "TopLayer", 2.0, 0.0),
            Component("U2", "c2", "TopLayer", 18.0, 0.0),
            Component("R1", "r1", "TopLayer", 10.0, 5.15),
            Component("R2", "r2", "TopLayer", 10.0, -5.15),
        ],
        pads=[
            Pad("U1", "1", "SIG", "TopLayer", 2.0, 0.0, 0.5, 0.5),
            Pad("U2", "1", "SIG", "TopLayer", 18.0, 0.0, 0.5, 0.5),
            Pad("R1", "1", "OBS1", "TopLayer", 10.0, 5.15, 0.8, 9.7),  # y in [+0.30, 10.0]
            Pad("R2", "1", "OBS2", "TopLayer", 10.0, -5.15, 0.8, 9.7),  # y in [-10.0, -0.30]
        ],
        polygons=[
            CopperPolygon("GND", "Inner1", ((0.0, -10.0), (20.0, -10.0), (20.0, 10.0), (0.0, 10.0)))
        ],
        design_rules=BoardDesignRules(min_clearance_mm=0.15, min_trace_width_mm=0.15),
    )
    cfg_se = AnchorRouteConfig(
        nets=("SIG",),
        spans=(
            SpanSpec(
                span_id="sp_se",
                start_endpoint="U1.1",
                end_endpoint="U2.1",
                nets=("SIG",),
                constraints=SpanConstraint(width_mm=0.20, clearance_mm=0.15, tune_allowed=False),
            ),
        ),
    )
    ar_se = plan_anchor_routes(b_se, cfg_se)
    assert ar_se.status == "planned", ar_se.blocked_reason
    assert len(ar_se.patches) == 1

    # 9) Multi-span differential route through waypoint anchors when U1 has P on -Y, N on +Y
    b_diff = BoardGeometry(
        name="multi_span_diff_polarity",
        outline=BoardOutline(((0.0, -10.0), (25.0, -10.0), (25.0, 10.0), (0.0, 10.0))),
        stackup=_stack4(),
        nets={
            "USB_DP": NetInfo("USB_DP"),
            "USB_DN": NetInfo("USB_DN"),
            "GND": NetInfo("GND", is_ground=True),
        },
        components=[Component("U1", "c1", "TopLayer", 1.0, 0.0)],
        pads=[
            Pad("U1", "1", "USB_DP", "TopLayer", 1.0, -0.15, 0.6, 0.18),
            Pad("U1", "2", "USB_DN", "TopLayer", 1.0, 0.15, 0.6, 0.18),
        ],
        polygons=[
            CopperPolygon("GND", "Inner1", ((0.0, -10.0), (25.0, -10.0), (25.0, 10.0), (0.0, 10.0)))
        ],
        design_rules=BoardDesignRules(min_clearance_mm=0.10, min_trace_width_mm=0.12),
    )
    cfg_diff = AnchorRouteConfig(
        pair="USB",
        nets=("USB_DP", "USB_DN"),
        impedance_tolerance_pct=30.0,
        anchors=(
            AnchorNode(node_id="A1", kind="waypoint", x_mm=9.0, y_mm=0.0, layer="TopLayer"),
            AnchorNode(node_id="A2", kind="waypoint", x_mm=18.0, y_mm=0.0, layer="TopLayer"),
        ),
        spans=(
            SpanSpec(
                span_id="sp1",
                start_endpoint="U1",
                end_endpoint="A1",
                pair="USB",
                nets=("USB_DP", "USB_DN"),
                constraints=SpanConstraint(
                    width_mm=0.15, gap_mm=0.15, clearance_mm=0.10, tune_allowed=False
                ),
            ),
            SpanSpec(
                span_id="sp2",
                start_endpoint="A1",
                end_endpoint="A2",
                pair="USB",
                nets=("USB_DP", "USB_DN"),
                constraints=SpanConstraint(
                    width_mm=0.15, gap_mm=0.15, clearance_mm=0.10, tune_allowed=False
                ),
            ),
        ),
    )
    ar_diff = plan_anchor_routes(b_diff, cfg_diff)
    assert ar_diff.status == "planned", (ar_diff.blocked_reason, ar_diff.rule_check_findings)
    assert ar_diff.rule_check_passed is True
    b_routed, _ = apply_patches_to_geometry(b_diff, ar_diff.patches)
    dfm_diff = run_copper_dfm(b_routed, placed_only=True)
    assert "D001" not in {f["code"] for f in dfm_diff["findings"]}


# ---------------------------------------------------------------------------
# Bug 6: collision_3d THT pin Z-sink exemption, multi-solid gull-wing leads, L-board outline
# ---------------------------------------------------------------------------


def _make_box_mesh(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, v_offset: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    v = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    f = (
        np.array(
            [
                [0, 2, 1],
                [0, 3, 2],
                [4, 5, 6],
                [4, 6, 7],
                [0, 1, 5],
                [0, 5, 4],
                [2, 3, 7],
                [2, 7, 6],
                [1, 2, 6],
                [1, 6, 5],
                [3, 0, 4],
                [3, 4, 7],
            ],
            dtype=np.int64,
        )
        + v_offset
    )
    return v, f


def test_collision_3d_tht_pin_sink_gullwing_leads_and_l_shaped_board_notch() -> None:
    v_pcb, f_pcb = _make_box_mesh(0, 0, 0.0, 30, 20, 1.6, 0)
    # J1: welded THT housing [4.8, 7.8]x[9.8, 12.8]x[1.6, 5.0] + pin [4.8, 5.2]x[9.8, 10.2]x[-2.5,
    # 1.6]
    v_h, f_h = _make_box_mesh(4.8, 9.8, 1.6, 7.8, 12.8, 5.0, 8)
    v_pin, f_pin = _make_box_mesh(4.8, 9.8, -2.5, 5.2, 10.2, 1.6, 16)
    # U1: gull-wing SOIC with plastic body at z in [2.6, 4.2] and separate lead solids seated at
    # z=1.6
    v_ubody, f_ubody = _make_box_mesh(17.0, 7.0, 2.6, 23.0, 13.0, 4.2, 24)
    v_ulead1, f_ulead1 = _make_box_mesh(16.0, 7.5, 1.6, 17.2, 12.5, 2.8, 32)
    v_ulead2, f_ulead2 = _make_box_mesh(22.8, 7.5, 1.6, 24.0, 12.5, 2.8, 40)

    snap = Mesh3DSnapshot(
        np.vstack([v_pcb, v_h, v_pin, v_ubody, v_ulead1, v_ulead2]),
        np.vstack([f_pcb, f_h, f_pin, f_ubody, f_ulead1, f_ulead2]),
    )
    board = BoardGeometry(
        name="tht_and_gullwing_3d",
        outline=BoardOutline(((0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0))),
        stackup=_stack4(),
        components=[
            Component("J1", "c1", "TopLayer", 6.3, 11.3, footprint="HDR-1x1"),
            Component("U1", "c2", "TopLayer", 20.0, 10.0, footprint="SOIC-8"),
        ],
        pads=[
            Pad("J1", "1", "GND", "Multi-Layer", 5.0, 10.0, 1.6, 1.6, drill_mm=1.0),
            Pad("U1", "1", "SIG", "TopLayer", 16.6, 10.0, 1.2, 5.0),
            Pad("U1", "2", "GND", "TopLayer", 23.4, 10.0, 1.2, 5.0),
        ],
    )
    res = run_collision_3d(snap, board=board, strict=True)
    assert not [f for f in res["findings"] if f["code"] == "HEIGHT"], res["findings"]
    assert res["verdict"] == "pass"

    # L-shaped board where U2 sits completely inside the missing [10, 30] x [10, 20] notch
    v_l1, f_l1 = _make_box_mesh(0, 0, 0.0, 30, 10, 1.6, 0)
    v_l2, f_l2 = _make_box_mesh(0, 10, 0.0, 10, 20, 1.6, 8)
    v_u2, f_u2 = _make_box_mesh(18, 14, 1.6, 22, 18, 3.0, 16)
    snap_l = Mesh3DSnapshot(np.vstack([v_l1, v_l2, v_u2]), np.vstack([f_l1, f_l2, f_u2]))
    board_l = BoardGeometry(
        name="l_shaped_3d",
        outline=BoardOutline(
            ((0.0, 0.0), (30.0, 0.0), (30.0, 10.0), (10.0, 10.0), (10.0, 20.0), (0.0, 20.0))
        ),
        stackup=_stack4(),
        components=[Component("U2", "c3", "TopLayer", 20.0, 16.0, footprint="MOD")],
        pads=[Pad("U2", "1", "GND", "TopLayer", 20.0, 16.0, 2.0, 2.0)],
    )
    res_l = run_collision_3d(snap_l, board=board_l, strict=True)
    oob = [f for f in res_l["findings"] if f["code"] == "OUT_OF_BOARD"]
    assert len(oob) == 1
    assert oob[0]["refdes"] == ["U2"]
    assert oob[0]["metrics"]["overhang_mm"] >= 4.0


# ---------------------------------------------------------------------------
# Bug 7 & Bug 8: Keepout prohibit_types / boundary slack, outside-board negative slack,
#                and same-net via drill hole off-center slice protection
# ---------------------------------------------------------------------------


def test_keepout_prohibit_types_and_exact_boundary_slack() -> None:
    comp_ko = KeepoutRegion(
        "TopLayer",
        ((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)),
        reason="height_limit",
        prohibit_types=("COMPONENT",),
    )
    board = BoardGeometry(
        name="keepout_types",
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0))),
        stackup=_stack4(),
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        keepouts=(comp_ko,),
        polygons=(
            CopperPolygon("GND", "TopLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))),
            CopperPolygon("GND", "BottomLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))),
        ),
        pours=(
            PourRegion(
                "pg1", "GND", "TopLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))
            ),
            PourRegion(
                "pg2", "GND", "BottomLayer", ((1.0, 1.0), (19.0, 1.0), (19.0, 9.0), (1.0, 9.0))
            ),
        ),
        design_rules=BoardDesignRules(min_clearance_mm=0.20),
    )

    # 1) COMPONENT-only keepout must NOT block tracks in corridor.Scene or stitching vias
    sc_comp = Scene(board, PatchConstraints(clearance_mm=0.20))
    win_comp = sc_comp.window("GND", "TopLayer", LineString([(2.0, 5.0), (18.0, 5.0)]), 1.0)
    slack_comp, _ = win_comp.slack(LineString([(2.0, 5.0), (18.0, 5.0)]), 0.20)
    assert slack_comp >= 0.0
    # The same path on a different net must still fail because of actual GND copper.
    axis = LineString([(2.0, 5.0), (18.0, 5.0)])
    assert sc_comp.window("VCC", "TopLayer", axis, 1.0).slack(axis, 0.20)[0] < 0

    st_plan = plan_pour_stitching(board, stitch_class="ground")
    assert len(st_plan.patches) >= 10

    # 2) Trace completely outside a TRACK keepout by +0.10 mm is legal (no extra electrical
    # clearance)
    track_ko = KeepoutRegion(
        "TopLayer",
        ((8.0, 2.0), (12.0, 2.0), (12.0, 8.0), (8.0, 8.0)),
        reason="track_ko",
        prohibit_types=("TRACK",),
    )
    sc_track = Scene(replace(board, keepouts=(track_ko,)), PatchConstraints(clearance_mm=0.20))
    win_track = sc_track.window("GND", "TopLayer", LineString([(2.0, 1.80), (18.0, 1.80)]), 1.0)
    slack_out, _ = win_track.slack(LineString([(2.0, 1.80), (18.0, 1.80)]), 0.20)
    assert slack_out == pytest.approx(0.10, abs=1e-6)


def test_stitch_keepouts_use_primitive_type_layer_and_physical_land_radius() -> None:
    rect = ((8, 2), (12, 2), (12, 8), (8, 8))
    board = BoardGeometry(
        name="ko", stackup=_stack4(), outline=BoardOutline(((0, 0), (20, 0), (20, 10), (0, 10)))
    )

    def placement(kind, layer):
        return _Placement(
            CopperScene(
                replace(board, keepouts=[KeepoutRegion(layer, rect, prohibit_types=(kind,))]),
                pixel_mm=0.05,
            ),
            "ground",
            clearance_mm=0.2,
        )

    land = (0.6, 0.3)
    site = (13, 5)
    stub = ([(7, 5), site], "TopLayer", 0.2)
    assert not placement("TRACK", "TopLayer").clear("GND", site, land, stub)
    assert placement("TRACK", "BottomLayer").clear("GND", site, land, stub)
    assert placement("VIA", "TopLayer").clear("GND", site, land, stub)
    assert placement("VIA", "SilkLayer").clear("GND", (10, 5), land)
    via_ko = placement("VIA", "Multi-Layer")
    assert not via_ko.clear("GND", (8 - 0.29, 5), land)
    assert via_ko.clear("GND", (8 - 0.35, 5), land)
    # The prefilter must not discard a centre that the exact land check accepts.
    assert via_ko.clearance_mask("GND")[via_ko.scene.grid.rc(8 - 0.35, 5)]


def test_corridor_rejects_outside_board_polygon_and_offcenter_samenet_via_drill_slice() -> None:
    board = BoardGeometry(
        name="corridor_edge_and_drill",
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0))),
        stackup=_stack4(),
        nets={"VCC": NetInfo("VCC", is_power=True)},
        pads=[
            Pad("U1", "1", "VCC", "TopLayer", 2.0, 5.0, 1.2, 1.2),
            Pad("U2", "1", "VCC", "TopLayer", 18.0, 5.0, 1.2, 1.2),
        ],
        traces=[TraceSegment("VCC", "TopLayer", (2.0, 5.0), (18.0, 5.0), 0.20)],
        # Adjacent same-net via at (10.0, 5.35) with drill [5.15, 5.55]; centered widening to 1.00
        # mm
        # would slice [4.50, 5.50] straight through 0.35 mm of the 0.40 mm drill barrel!
        vias=[
            Via(
                "VCC",
                10.0,
                5.35,
                drill_mm=0.40,
                pad_mm=0.70,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            )
        ],
    )

    # 1) Outside-board polygon even when board_edge_clearance_mm == 0.0 MUST have negative slack
    sc0 = Scene(board, PatchConstraints(board_edge_clearance_mm=0.0))
    outside_poly = Polygon([(25.0, 2.0), (28.0, 2.0), (28.0, 4.0), (25.0, 4.0)])
    win0 = sc0.window("VCC", "TopLayer", outside_poly, 1.0)
    slack_poly, reason_poly = win0.slack(outside_poly, 0.0)
    assert slack_poly < -5.0
    assert reason_poly == "board_edge_clearance"

    # 2) widen_patch must NOT accept centered widening that slices into the adjacent same-net via
    # drill
    sc_drill = Scene(board, PatchConstraints(clearance_mm=0.15, max_trace_width_mm=2.0))
    assert (
        sc_drill.centered(board.traces[0], 1.00) is None
    )  # obstacle check alone wouldn't catch own hole
    wp, reason = widen_patch(sc_drill, list(board.traces), board.traces[0], 1.00, "w_drill")
    if wp is not None:
        # If rescued by asymmetric shove away from y=5.35, verify the shifted route clears the
        # drill hole!
        patched, _ = apply_patches_to_geometry(board, [wp])
        drill_hole = Point(10.0, 5.35).buffer(0.20)
        for tr in patched.traces:
            if tr.net == "VCC":
                seg_body = LineString([tr.start_mm, tr.end_mm]).buffer(tr.width_mm / 2.0)
                assert seg_body.intersection(drill_hole).area < 1.0e-6
    else:
        assert "hole_clearance" in reason
