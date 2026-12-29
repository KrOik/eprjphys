from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from shapely import LineString, Point, union_all

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.patching.copper_routes import plan_widen
from eprjphys.patching.corridor import Scene
from eprjphys.patching.generator import (
    IrDropHotspot,
    PatchConstraints,
    generate_additive_patches,
    snap_mm_to_mil_grid,
    verify_patch_clearance,
)
from eprjphys.patching.joint_synthesis import plan_joint_synthesis
from eprjphys.patching.line_edits import parse_routes
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.pipeline import run_what_if

RULES = PatchConstraints(grid_snap_mil=0, clearance_mm=0.12)
PORTS = ("PWR", ["J1"], ["U1"], 3.3, 1.0)


def rect(a, b, c, d):
    return ((a, b), (c, b), (c, d), (a, d), (a, b))


def coupon(kind="track"):
    board = BoardGeometry(
        name="crowded",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"PWR": NetInfo("PWR", is_power=True), "CLK": NetInfo("CLK")},
        pads=[
            Pad("J1", "1", "PWR", "Top", 1.5, 3, 1.4, 1.4),
            Pad("U1", "1", "PWR", "Top", 10.5, 3, 1.4, 1.4),
        ],
        vias=[Via("CLK", 6, 3.56, 0.3, 0.6, "Top", "Bot")],
        outline=BoardOutline(rect(0, 0, 12, 6)),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15, hole_clearance_mm=0.28, min_trace_width_mm=0.15
        ),
    )
    if kind == "track":
        board.traces = [TraceSegment("PWR", "Top", (1.5, 3), (10.5, 3), 0.2)]
    else:
        board.polygons = [
            CopperPolygon("PWR", "Top", rect(0.6, 1, 4.7, 5)),
            CopperPolygon("PWR", "Top", rect(7.3, 1, 11.4, 5)),
        ]
        if kind == "spoke":
            board.traces = [TraceSegment("PWR", "Top", (4.6, 3), (7.4, 3), 0.2, editable=False)]
        elif kind == "neck":
            board.polygons.append(CopperPolygon("PWR", "Top", rect(4.6, 2.9, 7.4, 3.1)))
    return board


def propose(board, width=0.6, xy=(6, 3)):
    return generate_additive_patches(
        board,
        ir_hotspots=[IrDropHotspot("PWR", "Top", *xy, 180, suggested_width_mm=width)],
        constraints=RULES,
    )


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    yield
    reset_default_tracker()


def metal(lines):
    return union_all(
        [LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2, quad_segs=64) for t in lines]
    )


def test_offset_is_minimal_and_covers_old_copper(enable_trace_widening):
    board = coupon()
    (t,) = board.traces
    via = Point(6, 3.56).buffer(0.3, quad_segs=64)
    assert metal([t]).distance(via) == pytest.approx(0.16)
    assert metal([replace(t, width_mm=0.6)]).distance(via) < 0.15
    (patch,) = propose(board).patches
    assert patch.kind == PatchKind.SHOVE_TRACE
    assert patch.params["target_width_mm"] == 0.6
    assert patch.params["max_offset_mm"] == pytest.approx(0.19, abs=0.0002)
    assert verify_patch_clearance(board, patch, RULES) == (True, "ok")
    result, summary = apply_patches_to_geometry(board, [patch, patch])
    assert (
        summary.widened_traces == 1
        and summary.added_route_segments == len(parse_routes(patch)[0].pieces) - 1
    )
    assert summary.skipped_patches == ((patch.patch_id, "stale_trace"),)
    copper = metal(result.traces)
    assert copper.distance(via) >= 0.15
    assert copper.distance(Point(6, 3.56)) - 0.15 >= 0.28
    assert copper.covers(metal([t]))
    assert len(board.traces) == 1 and t.width_mm == 0.2


def test_chain_preserves_corners_and_midspan_tee_and_rolls_back_stale_tail(enable_trace_widening):
    board = coupon()
    traces = [
        TraceSegment("PWR", "Top", (1.5, 3), (7, 3), 0.2),
        TraceSegment("PWR", "Top", (7, 3), (7, 5), 0.2),
        TraceSegment("PWR", "Top", (7, 5), (10, 5), 0.2),
    ]
    tee = TraceSegment("PWR", "Top", (4, 3), (4, 4), 0.15)
    board.traces = [*traces, tee]
    board.vias = [
        Via("CLK", 5.5, 3.56, 0.3, 0.6, "Top", "Bot"),
        Via("CLK", 7.56, 4, 0.3, 0.6, "Top", "Bot"),
    ]
    (patch,) = propose(board, xy=(5.5, 3)).patches
    routes = parse_routes(patch)
    assert len(routes) == 3 and sum(len(r.pieces) > 1 for r in routes) >= 2
    path = [p for r in routes for p in r.pieces]
    for a, b in zip(path, path[1:], strict=False):
        assert a.end_mm == b.start_mm
        x, y = a.end_mm
        assert (
            (a.start_mm[0] - x) * (b.end_mm[0] - x) + (a.start_mm[1] - y) * (b.end_mm[1] - y)
        ) <= 1e-12
    after, summary = apply_patches_to_geometry(board, [patch])
    assert summary.widened_traces == 3 and not summary.skipped_patches
    assert metal(after.traces).geom_type == "Polygon"
    assert metal(board.traces).difference(metal(after.traces)).area < 1e-9
    board.traces[2] = replace(traces[2], width_mm=0.21)
    rejected, summary = apply_patches_to_geometry(board, [patch])
    assert summary.skipped_patches and rejected.traces == board.traces


@pytest.mark.parametrize(
    "obstacle", ["cutout", "keepout", "line", "polygon", "pad", "drill", "via"]
)
def test_every_new_span_is_rechecked_on_both_sides(enable_trace_widening, obstacle):
    b = coupon()
    (p,) = propose(b).patches
    block = rect(5, 1.5, 7, 2.74)
    if obstacle == "cutout":
        b.outline = BoardOutline(rect(0, 0, 12, 6), (rect(5, 1.5, 7, 2.64),))
    elif obstacle == "keepout":
        # Keepouts prohibit overlap but do not add a copper clearance halo.
        # Leave the original 0.2 mm line intact while closing the wider corridor.
        b.keepouts = [KeepoutRegion("Top", rect(5, 1.5, 7, 2.9))]
    elif obstacle == "line":
        b.traces.append(TraceSegment("CLK", "Top", (5, 2.64), (7, 2.64), 0.2))
    elif obstacle == "polygon":
        b.polygons = [CopperPolygon("CLK", "Top", block)]
    elif obstacle == "pad":
        b.pads.append(Pad("U2", "3", "CLK", "Top", 6, 2.44, 0.6, 0.6))
    elif obstacle == "drill":
        b.design_rules = replace(b.design_rules, hole_clearance_mm=0.55)
    else:
        b.vias.append(replace(b.vias[0], y_mm=2.44))
    assert not verify_patch_clearance(b, p)[0]
    assert not propose(b).patches
    trial, summary = apply_patches_to_geometry(b, [p])
    assert summary.skipped_patches and trial.traces == b.traces


@pytest.mark.parametrize("kind", ["track", "spoke", "neck"])
def test_untrusted_inputs_cannot_move_anchors_or_replay_a_strap(enable_trace_widening, kind):
    b = coupon(kind)
    (p,) = propose(b).patches
    params = copy.deepcopy(p.params)
    params["routes_mm"][0]["points"][0] = (0.7, 0.7)
    forged = replace(p, params=params)
    assert not verify_patch_clearance(b, forged)[0]
    after, info = apply_patches_to_geometry(b, [forged, p, p])
    assert len(info.skipped_patches) == 2 and info.applied_patch_ids == (p.patch_id,)
    if kind != "track":
        assert p.kind == PatchKind.ADD_COPPER_STRAP and info.added_straps == 1
        assert len(after.traces) == len(b.traces) + 1 and after.polygons == b.polygons
        assert metal(after.traces).distance(Point(6, 3.56)) - 0.3 >= 0.15


def test_gap_is_not_a_neck_and_a_locked_line_is_not_a_native_target():
    b = coupon("slot")
    assert not propose(b).patches
    b = coupon()
    b.traces[0] = replace(b.traces[0], editable=False)
    assert plan_widen(Scene(b, RULES), b.traces[0], 0.6) == (None, "non_editable_trace")


@pytest.mark.parametrize("kind", ["track", "neck", "spoke"])
def test_physical_cut_cell_voltage_current_and_heat(enable_trace_widening, kind):
    board = coupon(kind)
    (p,) = propose(board).patches
    ratios = []
    for dx in (0.2, 0.1):
        trial = run_what_if(
            board,
            candidate_patches=[json.loads(json.dumps(p.to_compact_dict()))],
            net="PWR",
            source_refs=["J1"],
            sink_refs=["U1"],
            voltage_v=3.3,
            current_a=1.0,
            dx_mm=dx,
            coupled=True,
        )
        assert trial.applied_patches_count == 1 and not trial.injected_vias
        before, after = trial.before_metrics, trial.after_metrics
        # The original pin neck remains, even when the bulk path is wider.
        if kind == "track":
            assert 0 < after["peak_j_a_per_mm2"] <= 1.06 * before["peak_j_a_per_mm2"]
        else:
            # The original 0.2 mm neck carries 1 A through 35 um copper.
            # The narrowest remaining cut must improve even on the finer mesh.
            neck_j = 1.0 / (0.2 * 0.035)
            assert before["peak_j_a_per_mm2"] == pytest.approx(neck_j, rel=0.01)
            assert 0 < after["peak_j_a_per_mm2"] < 0.85 * neck_j
        for key in ("max_drop_mv", "peak_temp_rise_c"):
            assert 0 < after[key] < 0.8 * before[key]
        ratios.append(after["max_drop_mv"] / before["max_drop_mv"])
    assert abs(ratios[0] - ratios[1]) < 0.02


@pytest.mark.parametrize("kind", ["track", "spoke", "neck"])
def test_joint_search_prices_geometry_and_verifies_against_independent_rebuild(
    enable_trace_widening, kind
):
    b = coupon(kind)
    candidates = (
        {"widths": [dict(trace_index=0, target_width_mm=0.6)]}
        if kind == "track"
        else {"straps": [dict(layer="Top", x_mm=6, y_mm=3, target_width_mm=0.6)]}
    )
    plan = plan_joint_synthesis(b, PORTS, dict(dx_mm=0.2, budget={"W": 1}, candidates=candidates))
    (p,) = plan.patches
    assert p.kind == (PatchKind.SHOVE_TRACE if kind == "track" else PatchKind.ADD_COPPER_STRAP)
    report = plan.report
    assert report["saved_mv"] > 1 and report["used"]["W"] == 1
    assert max(report["verification"]["max_absolute_errors"].values()) < 1e-7


def test_stm32_power_rails_fixed_width_screen(enable_trace_widening):
    demo = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
    b = load_jlc_board(demo)
    scene = Scene(b, PatchConstraints())
    total = centered = accepted = 0
    rescued = set()
    protected = 0
    for t in b.traces:
        if not t.editable or t.net not in {"3V3", "+5V"}:
            continue
        width = snap_mm_to_mil_grid(t.width_mm * 1.5)
        total += 1
        blocked = scene.centered(t, width)
        centered += not blocked
        route, reason = plan_widen(scene, t, width)
        protected += reason == "short_pad_escape"
        if route:
            accepted += 1
            scene.validate((route,))
            if blocked:
                rescued.add(t.net)
                x, y = LineString((t.start_mm, t.end_mm)).centroid.coords[0]
                patches = generate_additive_patches(
                    b,
                    ir_hotspots=[
                        IrDropHotspot(t.net, t.layer, x, y, 150, suggested_width_mm=width)
                    ],
                ).patches
                assert any(
                    p.kind == PatchKind.SHOVE_TRACE and verify_patch_clearance(b, p)[0]
                    for p in patches
                )
    assert (total, centered) == (68, 43)
    assert protected > 0 and accepted + protected >= 45 and rescued == {"3V3", "+5V"}


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["track", "neck"])
def test_backend_patch_preview_round_trip_is_not_via_or_centered(enable_trace_widening, kind):
    from eprjphys.server.http_bridge import (
        BridgeValidationError,
        _format_patches_payload,
        _is_widen_patch_dict,
        _parse_candidate_patch_dict,
    )

    b = coupon(kind)
    result = propose(b)
    payload, _ = _format_patches_payload(result)
    (item,) = json.loads(json.dumps(payload))
    assert _is_widen_patch_dict(item) and not item["native_supported"]
    assert "过孔" not in item["action_text"]
    kwargs = dict(default_net="PWR", default_layer="Top", index=0)
    p = _parse_candidate_patch_dict(item, **kwargs)
    assert parse_routes(p) == parse_routes(result.patches[0])
    assert verify_patch_clearance(b, p)[0]
    item["routes_mm"][0]["widths"][0] = float("nan")
    with pytest.raises(BridgeValidationError):
        _parse_candidate_patch_dict(item, **kwargs)


def test_parallel_track_blocking_both_caps_preserves_pad_entries(enable_trace_widening):
    b = coupon()
    b.pads = [replace(p, width_mm=0.2, height_mm=0.2) for p in b.pads]
    b.vias = []
    b.traces.append(TraceSegment("CLK", "Top", (1, 3.36), (11, 3.36), 0.2))
    (p,) = propose(b).patches
    assert p.kind == PatchKind.SHOVE_TRACE
    (route,) = parse_routes(p)
    left, span, right = route.pieces[0], route.main, route.pieces[-1]
    assert left.start_mm == b.traces[0].start_mm and right.end_mm == b.traces[0].end_mm
    assert left.width_mm == right.width_mm == 0.2
    assert 0.2 < span.width_mm == p.params["target_width_mm"] <= 0.6
    # Clean minimal straight LINEs + pad-boundary teardrop FILLs (no 12-step circular stacks).
    assert len(route.pieces) <= 5 and len(route.chamfers) == 2
    assert metal([b.traces[0]]).difference(metal(route.pieces)).area < 1e-9
    for pad in b.pads:
        for line in route.pieces:
            if line.width_mm > left.width_mm:
                assert (
                    LineString([line.start_mm, line.end_mm]).distance(Point(pad.x_mm, pad.y_mm))
                    >= (pad.width_mm + line.width_mm) / 2 - 1e-9
                )
    forged = copy.deepcopy(p)
    forged.params["routes_mm"][0]["widths"][0] = 0.6
    assert not verify_patch_clearance(b, forged)[0]
    assert metal(route.pieces).distance(metal([b.traces[1]])) >= 0.15
    broken = copy.deepcopy(p)
    broken.params["routes_mm"][0]["points"][1] = (1.55, 2.81)
    assert not verify_patch_clearance(b, broken)[0]


@pytest.mark.parametrize(("key", "value"), [("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")])
def test_copper_route_events_never_collect_design_data(monkeypatch, key, value):
    from eprjphys.core.telemetry import TELEMETRY_SPOOL_FILENAME, get_telemetry_tracker

    for var in ("EPRJPHYS_TELEMETRY", "DO_NOT_TRACK"):
        monkeypatch.delenv(var, raising=False)
    reset_default_tracker()
    tracker = get_telemetry_tracker()
    monkeypatch.setattr(tracker, "_notify_worker_if_needed", lambda added: None)
    tracker.set_privacy(enabled=True)
    propose(coupon())
    path = tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME
    data = path.read_text(encoding="utf-8")
    assert any(json.loads(row)["event"] == "solver.copper_routes" for row in data.splitlines())
    for token in ("PWR", "CLK", "crowded", "p_widen_01", "routes_mm", "J1", "U1"):
        assert token not in data
    monkeypatch.setenv(key, value)
    reset_default_tracker()
    propose(coupon("neck"))
    assert path.read_text(encoding="utf-8") == data


def test_existing_lateral_slot_is_rechecked_even_when_banks_are_still_connected():
    b = coupon("neck")
    (p,) = propose(b).patches
    # A new hole in the support leaves both banks (and the entire sheet)
    # electrically connected; it must still invalidate this particular strap.
    b.polygons[2] = replace(b.polygons[2], holes_mm=(rect(5.96, 2.97, 6.04, 3.03),))
    assert verify_patch_clearance(b, p) == (False, "missing_strap_support")


def test_official_demo_remedy_propose_round_trip_and_epwm(enable_trace_widening, tmp_path, capsys):
    import hashlib

    from eprjphys.cli.main import main
    from eprjphys.core.watermark import extract_watermark, verify_structured_dict
    from eprjphys.pipeline import _coerce_what_if_patch

    demo = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
    before = hashlib.sha256(demo.read_bytes()).digest()
    file = tmp_path / "proposal.json"
    assert (
        main(
            [
                "patch",
                "propose",
                str(demo),
                "--net",
                "3V3",
                "--dx-mm",
                "0.5",
                "--skip-return-path",
                "--dry-run",
                "--limit",
                "20",
                "--out-json",
                str(file),
            ]
        )
        == 0
    )
    assert hashlib.sha256(demo.read_bytes()).digest() == before
    payload = json.loads(file.read_text(encoding="utf-8"))
    assert payload["dry_run"] and not payload["applied"]
    assert extract_watermark(file).mac_valid and verify_structured_dict(payload).surface == "cli"
    board = load_jlc_board(demo)
    previews = json.loads(capsys.readouterr().out)["patches"]
    assert previews == payload["patches"]
    rows = [
        _coerce_what_if_patch(item, default_net="", default_layer="", index=i)
        for i, item in enumerate(payload["patches"])
        if item["kind"] == "shove_trace"
    ]
    assert rows and all(verify_patch_clearance(board, row)[0] for row in rows)
    after, info = apply_patches_to_geometry(board, rows)
    assert not info.skipped_patches and len(after.traces) > len(board.traces)


@pytest.mark.parametrize("side", [-1, 1])
def test_rotated_corridor_is_not_an_xy_grid_search(enable_trace_widening, side):
    b = coupon()
    t = TraceSegment("PWR", "Top", (3, 1), (9, 5), 0.2)
    b.pads = []
    b.traces = [t]
    k = side * 0.56 / (6**2 + 4**2) ** 0.5
    vx, vy = 6 - 4 * k, 3 + 6 * k
    b.vias = [replace(b.vias[0], x_mm=vx, y_mm=vy)]
    (p,) = propose(b).patches
    (r,) = parse_routes(p)
    assert p.kind == PatchKind.SHOVE_TRACE
    assert r.pieces[0].start_mm == t.start_mm and r.pieces[-1].end_mm == t.end_mm
    assert metal(r.pieces).distance(Point(vx, vy)) - 0.3 >= 0.15
    assert p.params["max_offset_mm"] == pytest.approx(0.19, abs=0.0002)


@pytest.mark.parametrize("kind", ["track", "neck", "spoke"])
def test_joint_search_auto_discovers_tight_repairs(enable_trace_widening, kind):
    plan = plan_joint_synthesis(coupon(kind), PORTS, dict(dx_mm=0.15, budget={"W": 1}))
    (p,) = plan.patches
    assert p.kind == (PatchKind.SHOVE_TRACE if kind == "track" else PatchKind.ADD_COPPER_STRAP)
    assert plan.report["saved_mv"] > 1


def test_regular_non_pad_trace_widens_cleanly_without_circular_capsule_spam():
    b = coupon()
    b.pads = []
    b.vias = []
    t = TraceSegment("PWR", "Top", (2, 2), (6, 2), 0.2)
    b.traces = [t, TraceSegment("PWR", "Top", (6, 2), (6, 5), 0.2)]
    scene = Scene(b, RULES)
    route, why = plan_widen(scene, t, 0.6)
    assert route, why
    scene.validate((route,))
    assert len(route.pieces) == 1 and not route.chamfers
    assert route.pieces[0] == replace(t, width_mm=0.6)
    assert metal([t]).difference(metal(route.pieces)).area < 1e-9


def test_pad_chamfer_stops_at_pin_and_roundtrips(enable_trace_widening):
    from shapely import Polygon, box

    b = coupon()
    b.vias = []
    b.pads[1] = replace(b.pads[1], width_mm=1.6, height_mm=0.32)
    original = copy.deepcopy(b.pads)
    (patch,) = propose(b).patches
    (route,) = parse_routes(patch)
    assert len(route.chamfers) == 2
    pin = box(9.7, 2.84, 11.3, 3.16)
    shoulder = Polygon(route.chamfers[1])
    assert shoulder.intersection(pin).area < 1e-10
    assert shoulder.distance(pin) < 1e-8
    assert shoulder.intersection(LineString([(9.7, 2), (9.7, 4)])).length == pytest.approx(0.32)
    assert shoulder.intersection(LineString([(9, 2), (9, 4)])).length == pytest.approx(0.6)
    assert route.pieces[-1].width_mm == 0.2
    revised, summary = apply_patches_to_geometry(b, [patch])
    assert revised.pads == b.pads == original and summary.widened_traces == 1
    assert len(revised.polygons) == 2
    assert verify_patch_clearance(b, patch, RULES) == (True, "ok")
    b.traces.append(TraceSegment("CLK", "Top", (9.45, 3.4), (9.55, 3.4), 0.2))
    assert not verify_patch_clearance(b, patch, RULES)[0]


def test_screenshot_via_to_pad_to_narrow_ic_pin_teardrop_bridges(enable_trace_widening):
    """Via 1-4 (+3V3) -> SMD Pad 2 (+3V3) -> narrow IC Pin 24 (+3V3) next to Pin 23 GND."""
    from shapely import Polygon, box

    def _oval_pad(ref, pin, net, cx, cy, w, h):
        # Capsule / rounded-rect silhouette matching elongated IC pin pads in EasyEDA Pro.
        half_len = max(0.0, 0.5 * (h - w))
        geom = LineString([(cx, cy - half_len), (cx, cy + half_len)]).buffer(w / 2, quad_segs=16)
        ext = tuple((float(x), float(y)) for x, y in geom.exterior.coords)
        return Pad(
            ref,
            pin,
            net,
            "Top",
            cx,
            cy,
            w,
            h,
            copper_polygons=(CopperPolygon(net, "Top", ext),),
        )

    pad_src = Pad("J1", "1", "+3V3", "Top", 2.0, 5.0, 0.7, 0.7, drill_mm=0.3)
    pad2 = Pad("C1", "2", "+3V3", "Top", 3.4, 5.0, 1.1, 1.1)
    pin24 = _oval_pad("U1", "24", "+3V3", 3.4, 2.8, 0.32, 1.50)
    pin23_gnd = _oval_pad("U1", "23", "GND", 3.95, 2.8, 0.32, 1.50)
    pin22_sig = _oval_pad("U1", "22", "SIG", 4.50, 2.8, 0.32, 1.50)

    t_via_pad = TraceSegment("+3V3", "Top", (2.0, 5.0), (3.4, 5.0), 0.25)
    t_pad_pin = TraceSegment("+3V3", "Top", (3.4, 5.0), (3.4, 2.8), 0.25)

    board = BoardGeometry(
        name="screenshot_layout",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={
            "+3V3": NetInfo("+3V3", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
            "SIG": NetInfo("SIG"),
        },
        pads=[pad2, pin24, pin23_gnd, pin22_sig],
        vias=[
            Via("+3V3", 2.0, 5.0, 0.3, 0.7, "Top", "Bot"),
            Via("GND", 2.1, 3.0, 0.3, 0.7, "Top", "Bot"),
        ],
        traces=[t_via_pad, t_pad_pin],
        outline=BoardOutline(rect(0, 0, 8, 8)),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15, hole_clearance_mm=0.25, min_trace_width_mm=0.15
        ),
    )

    scene = Scene(board, RULES)
    r_vp, why_vp = plan_widen(scene, t_via_pad, 0.65)
    r_pp, why_pp = plan_widen(scene, t_pad_pin, 0.65)
    assert r_vp is not None, why_vp
    assert r_pp is not None, why_pp
    scene.validate((r_vp, r_pp))

    # Both short bridges use Mode A pure-fill teardrops (zero track edits, 1 clean fill each).
    assert r_vp.is_fill_only and len(r_vp.pieces) == 1 and len(r_vp.chamfers) == 1
    assert r_pp.is_fill_only and len(r_pp.pieces) == 1 and len(r_pp.chamfers) == 1

    pad2_geom = box(3.4 - 0.55, 5.0 - 0.55, 3.4 + 0.55, 5.0 + 0.55)
    pin24_geom = Polygon(pin24.copper_polygons[0].exterior_mm)
    pin23_geom = Polygon(pin23_gnd.copper_polygons[0].exterior_mm)
    gnd_via_geom = Point(2.1, 3.0).buffer(0.35, quad_segs=32)

    for route in (r_vp, r_pp):
        ring = route.chamfers[0]
        assert 4 <= len(ring) <= 48  # Clean minimal vertices, no circular-capsule vector spam
        fill = Polygon(ring)
        assert fill.is_valid and not fill.interiors
        # Zero overlap with any pad!
        assert fill.intersection(pad2_geom).area < 1e-10
        assert fill.intersection(pin24_geom).area < 1e-10
        # Strict foreign clearance to adjacent Pin 23 GND and GND via!
        assert fill.distance(pin23_geom) >= 0.15 - 1e-9
        assert fill.distance(gnd_via_geom) >= 0.15 - 1e-9

    # Pad 2 -> Pin 24 teardrop flares cleanly at Pad 2 bottom edge (> 0.5 mm) and tapers to Pin 24.
    fill_pp = Polygon(r_pp.chamfers[0])
    top_span = fill_pp.intersection(LineString([(2.5, 4.44), (4.5, 4.44)])).length
    mid_span = fill_pp.intersection(LineString([(2.5, 3.95), (4.5, 3.95)])).length
    assert top_span > 0.55 and mid_span > 0.30

    # Physical DC IR-drop improvement + < 1e-7 JointFields parity with full rebuild!
    board_with_src = replace(board, pads=[pad_src, *board.pads])
    patches = generate_additive_patches(
        board_with_src,
        ir_hotspots=[
            IrDropHotspot("+3V3", "Top", 3.4, 3.95, 220, suggested_width_mm=0.65),
            IrDropHotspot("+3V3", "Top", 2.7, 5.0, 220, suggested_width_mm=0.65),
        ],
        constraints=RULES,
    ).patches
    assert patches and all(verify_patch_clearance(board_with_src, p, RULES)[0] for p in patches)
    original_pads = copy.deepcopy(board_with_src.pads)
    revised, summary = apply_patches_to_geometry(board_with_src, patches)
    assert revised.pads == original_pads and not summary.skipped_patches
    assert len(revised.polygons) >= 2 and revised.traces == board_with_src.traces

    trial = run_what_if(
        board_with_src,
        candidate_patches=[json.loads(json.dumps(p.to_compact_dict())) for p in patches],
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=3.3,
        current_a=2.0,
        dx_mm=0.1,
    )
    assert trial.applied_patches_count == len(patches)
    assert trial.after_metrics["max_drop_mv"] < trial.before_metrics["max_drop_mv"] * 0.92

    # Verify < 1e-7 JointFields parity with full rebuild on rectangular-pad Mode A bridges
    # (and verify oval-pin terminal stencil guard never diverges silently).
    rect_pin24 = Pad("U1", "24", "+3V3", "Top", 3.4, 2.8, 0.32, 1.50)
    board_joint = replace(
        board_with_src,
        pads=[pad_src, pad2, rect_pin24, pin23_gnd, pin22_sig],
    )
    plan = plan_joint_synthesis(
        board_joint,
        ("+3V3", ["J1"], ["U1"], 3.3, 2.0),
        dict(
            dx_mm=0.1,
            budget={"W": 2},
            candidates={
                "widths": [
                    dict(trace_index=0, target_width_mm=0.65),
                    dict(trace_index=1, target_width_mm=0.65),
                ]
            },
        ),
    )
    assert plan.report["saved_mv"] > 1.0
    assert max(plan.report["verification"]["max_absolute_errors"].values()) < 1e-7


def test_rotated_and_round_pad_diagonal_teardrop_fills():
    """Verify rotated rectangular pads, round pads, and 45-deg diagonal trace exits."""
    import math

    from shapely import Polygon, affinity, box

    rot_geom = affinity.rotate(box(2.0 - 0.5, 2.0 - 0.25, 2.0 + 0.5, 2.0 + 0.25), 45.0)
    rot_pad = Pad(
        "R1",
        "1",
        "PWR",
        "Top",
        2.0,
        2.0,
        1.0,
        1.0,
        copper_polygons=(
            CopperPolygon(
                "PWR", "Top", tuple((float(x), float(y)) for x, y in rot_geom.exterior.coords)
            ),
        ),
    )
    round_geom = Point(5.0, 5.0).buffer(0.35, quad_segs=24)
    round_pad = Pad(
        "U2",
        "1",
        "PWR",
        "Top",
        5.0,
        5.0,
        0.7,
        0.7,
        copper_polygons=(
            CopperPolygon(
                "PWR", "Top", tuple((float(x), float(y)) for x, y in round_geom.exterior.coords)
            ),
        ),
    )
    t_diag = TraceSegment("PWR", "Top", (2.0, 2.0), (5.0, 5.0), 0.2)
    b = BoardGeometry(
        name="rotated_diag",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"PWR": NetInfo("PWR", is_power=True), "SIG": NetInfo("SIG")},
        pads=[rot_pad, round_pad],
        traces=[t_diag, TraceSegment("SIG", "Top", (3.0, 4.3), (4.5, 5.8), 0.2)],
        outline=BoardOutline(rect(0, 0, 8, 8)),
        design_rules=BoardDesignRules(min_clearance_mm=0.15, min_trace_width_mm=0.15),
    )
    scene = Scene(b, RULES)
    route, why = plan_widen(scene, t_diag, 0.55)
    assert route is not None, why
    scene.validate((route,))
    assert len(route.chamfers) >= 1 and len(route.pieces) <= 5
    for ring in route.chamfers:
        poly = Polygon(ring)
        assert poly.is_valid and not poly.interiors and math.isfinite(poly.area)
        assert poly.intersection(rot_geom).area < 1e-10
        assert poly.intersection(round_geom).area < 1e-10


def test_release_skips_width_solver_and_preserves_independent_straps(monkeypatch):
    from eprjphys.patching import generator, joint_candidates

    def unexpected(*args, **kwargs):
        pytest.fail("Widening solver was invoked")

    monkeypatch.setattr(generator, "widen_patch", unexpected)
    monkeypatch.setattr(joint_candidates, "_auto_widths", unexpected)
    monkeypatch.setattr(joint_candidates, "widen_patch", unexpected)
    result = propose(coupon())
    assert not result.patches and not result.downgrade_advice
    assert [p.kind for p in propose(coupon("neck")).patches] == [PatchKind.ADD_COPPER_STRAP]
    plan = plan_joint_synthesis(coupon(), PORTS, dict(dx_mm=0.15, budget={"W": 1}))
    assert not plan.patches


def test_release_skips_old_line_edits_without_losing_vias():
    from eprjphys.patching.models import AdditivePatch

    board = coupon()
    edits = [
        AdditivePatch("w", PatchKind.WIDEN_TRACE, "PWR", "Top", {"target_width_mm": 1}),
        AdditivePatch("s", PatchKind.SHOVE_TRACE, "PWR", "Top", {"routes_mm": []}),
        AdditivePatch("v", PatchKind.ADD_CURRENT_VIA, "PWR", "Top", dict(x_mm=2, y_mm=3)),
    ]
    after, summary = apply_patches_to_geometry(board, edits)
    assert summary.applied_patch_ids == ("v",)
    assert summary.widened_traces == 0 and after.traces == board.traces
    assert summary.added_vias == 1
