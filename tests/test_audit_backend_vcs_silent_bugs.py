"""Regression tests for the 12 backend/VCS/cache/bridge silent calculation & contract bugs."""

from __future__ import annotations

import hashlib
import json
import time
from io import BytesIO
from pathlib import Path

import pytest

from eprjphys.core.evidence import compare_metrics
from eprjphys.core.intent import DevicePowerIntent, PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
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
from eprjphys.core.stackup_presets import apply_stackup_preset, list_stackup_presets
from eprjphys.orchestration.analysis import _run_roi_refinement_if_requested, run_board_analysis
from eprjphys.orchestration.board_cache import compute_geometry_hash
from eprjphys.orchestration.rail_scan import scan_all_rails
from eprjphys.patching.joint_search import validate_config
from eprjphys.report.board_diff import compute_board_diff
from eprjphys.server.bridge.findings import _hotspot_trace_key, _merge_nearby_hotspots
from eprjphys.server.http_bridge import CachedBoardEntry, create_bridge_server
from eprjphys.solvers.field_whatif import evaluate_whatif_local_roi
from eprjphys.solvers.joint_impedance import PdnSweep
from eprjphys.solvers.return_path import BoardReturnPathCrossing, ReturnPathIssueKind
from eprjphys.vcs.archive import (
    SNAPSHOT_SCHEMA_VERSION,
    _build_bom,
    _build_geometry,
    _build_netlist,
    _build_stackup,
    canonicalize_snapshot_bytes,
)
from eprjphys.vcs.ci.constraints import evaluate_constraints
from eprjphys.vcs.ci.gates import _evaluate_rail_gates
from eprjphys.vcs.manifest import ConstraintsConfig, GatesConfig
from eprjphys.vcs.metric_catalog import quality_direction
from eprjphys.vcs.report_queries import read_gate
from eprjphys.vcs.semantic_diff import compute_semantic_diff, snapshot_from_board_geometry
from eprjphys.vcs.semantic_diff_physics import attach_physics_diff
from eprjphys.vcs.store import HardwareRepo
from eprjphys.vcs.visual_diff import render_visual_diff_html
from eprjphys.vcs.visual_diff_sparklines import _extract_ledger_series


def _two_layer_stack() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("Dielectric1", 2, "dielectric", 0.2e-3, material="FR4", permittivity=4.5),
        StackupLayer("BottomLayer", 3, "copper", 35e-6),
    ]


def _four_layer_stack() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("Dielectric1", 2, "dielectric", 0.5e-3, material="FR4", permittivity=4.5),
        StackupLayer("InnerLayer1", 3, "copper", 35e-6),
        StackupLayer("Dielectric2", 4, "dielectric", 0.8e-3, material="FR4", permittivity=4.5),
        StackupLayer("InnerLayer2", 5, "copper", 35e-6),
        StackupLayer("Dielectric3", 6, "dielectric", 0.2e-3, material="FR4", permittivity=4.5),
        StackupLayer("BottomLayer", 7, "copper", 35e-6),
    ]


def _call_bridge_handler(srv, method_name: str, payload_dict: dict) -> tuple[int, dict]:
    handler_cls = srv.RequestHandlerClass
    h = handler_cls.__new__(handler_cls)
    h.server = srv
    h.headers = {"Content-Type": "application/json"}
    h.client_address = ("127.0.0.1", 55555)
    h.rfile = BytesIO()
    h.wfile = BytesIO()
    sent: dict = {}

    def fake_send_json(status, obj, extra_headers=None):
        sent["status"] = int(status)
        sent["body"] = obj

    h._send_json = fake_send_json
    getattr(h, method_name)(json.dumps(payload_dict).encode("utf-8"))
    return sent["status"], sent["body"]


# ---------------------------------------------------------------------------
# Bug 1: CI S3 _evaluate_rail_gates must fail on open/unsolvable declared rails
# ---------------------------------------------------------------------------
def test_bug01_ci_rail_gate_blocks_open_circuit_declared_rail() -> None:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="open_pwr",
        stackup=_two_layer_stack(),
        outline=outline,
        nets={"VCC": NetInfo("VCC", is_power=True)},
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U_LOAD", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 2.0, 5.5, 0.8, 0.8),
            Pad("U_LOAD", "1", "VCC", "TopLayer", 18.0, 5.5, 0.8, 0.8),
        ],
        traces=[
            # 4 mm gap in the middle -> completely open circuit!
            TraceSegment("VCC", "TopLayer", (2.0, 5.5), (8.0, 5.5), 0.5),
            TraceSegment("VCC", "TopLayer", (12.0, 5.5), (18.0, 5.5), 0.5),
        ],
    )
    intent = PowerIntent(
        rails=[
            PowerRailIntent(
                net="VCC",
                nominal_voltage_v=1.2,
                max_current_a=3.0,
                source_refs=["J1"],
                load_refs=["U_LOAD"],
            )
        ]
    )
    scan_res = scan_all_rails(board, intent=intent, dx_mm=0.5)
    assert scan_res.rails == []
    assert "VCC" in scan_res.skipped_rails

    findings, metrics = _evaluate_rail_gates(
        scan_res, GatesConfig(max_ir_drop_mv=50.0), "S3:physics"
    )
    assert metrics["rails_scanned"] == 0
    assert metrics["rails_skipped"] == 1
    assert any(
        f["rule_id"] == "GATE_RAIL_UNSOLVABLE"
        and f["severity"] == "error"
        and f["net"] == "VCC"
        for f in findings
    )


# ---------------------------------------------------------------------------
# Bug 2: _run_loop_ir_if_requested must NOT forge gnd_bounce_mv = 0.0 on open GND
# ---------------------------------------------------------------------------
def test_bug02_open_ground_return_never_reports_zero_gnd_bounce(monkeypatch) -> None:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="open_gnd",
        stackup=_two_layer_stack(),
        outline=outline,
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U_LOAD", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 2.0, 5.5, 0.8, 0.8),
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 4.5, 0.8, 0.8),
            Pad("U_LOAD", "1", "VCC", "TopLayer", 18.0, 5.5, 0.8, 0.8),
            Pad("U_LOAD", "2", "GND", "BottomLayer", 18.0, 4.5, 0.8, 0.8),
        ],
        traces=[
            TraceSegment("VCC", "TopLayer", (2.0, 5.5), (18.0, 5.5), 2.0),
            TraceSegment("GND", "BottomLayer", (2.0, 4.5), (8.0, 4.5), 0.5),
            TraceSegment("GND", "BottomLayer", (12.0, 4.5), (18.0, 4.5), 0.5),
        ],
    )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VCC",
                nominal_voltage_v=1.2,
                max_current_a=3.0,
                source_refs=["J1"],
                load_refs=["U_LOAD"],
            )
        ],
    )
    bundle = run_board_analysis(board, net="VCC", intent=intent, dx_mm=0.25, include_loop_gnd=True)
    assert isinstance(bundle.loop_ir_result, dict)
    assert bundle.loop_ir_result["gnd_return_open"] is True
    assert bundle.loop_ir_result["gnd_bounce_mv"] is None
    assert bundle.loop_ir_result["loop_drop_mv"] is None
    assert bundle.loop_ir_result.get("error")

    # Also verify _run_roi_refinement_if_requested records degraded_reason on failure
    import eprjphys.orchestration.analysis as ana_mod

    monkeypatch.setattr(
        ana_mod,
        "_find_optional_solver_fn",
        lambda *_a, **_k: (lambda *_args, **_kw: (_ for _ in ()).throw(RuntimeError("roi boom"))),
    )
    roi_deg = _run_roi_refinement_if_requested(
        board,
        "VCC",
        ir_res=bundle.ir_result,
        source_refs=["J1"],
        sink_refs=["U_LOAD"],
        voltage_v=1.2,
        current_a=3.0,
    )
    assert isinstance(roi_deg, dict)
    assert roi_deg["status"] == "degraded"
    assert "roi boom" in roi_deg["degraded_reason"]


# ---------------------------------------------------------------------------
# Bug 3: VCS archive & semantic_diff_snapshot preserve holes_mm, split islands & pad polygons
# ---------------------------------------------------------------------------
def _make_archive_snapshot(b: BoardGeometry, sha: str) -> dict:
    snap = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "source_path": "test.epro2",
        "source_format": "jlc-epro2",
        "source_sha256": sha,
        "canonical_sha256": "",
        "board_meta": {
            "name": b.name,
            "layer_count": 2,
            "bbox_mm": [0.0, 0.0, 20.0, 20.0],
            "width_mm": 20.0,
            "height_mm": 20.0,
        },
        "stackup": _build_stackup(b),
        "bom": _build_bom(b, {}),
        "netlist": _build_netlist(b),
        "geometry": _build_geometry(b),
    }
    snap["canonical_sha256"] = hashlib.sha256(canonicalize_snapshot_bytes(snap)).hexdigest()
    return snap


def test_bug03_vcs_snapshot_detects_slotted_ground_pours_and_rotated_pad_polygons() -> None:
    stack = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("BottomLayer", 2, "copper", 35e-6),
    ]
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)))
    pour = PourRegion(
        pour_id="P1",
        net="GND",
        layer="BottomLayer",
        exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)),
    )

    board_solid = BoardGeometry(
        name="test",
        stackup=stack,
        outline=outline,
        pours=[pour],
        nets={"GND": NetInfo("GND", is_ground=True), "USB_DP": NetInfo("USB_DP", is_high_speed=True)},
        polygons=[
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)),
                holes_mm=(),
            )
        ],
        traces=[TraceSegment("USB_DP", "TopLayer", (2.0, 10.0), (18.0, 10.0), 0.2)],
    )
    board_slotted = BoardGeometry(
        name="test",
        stackup=stack,
        outline=outline,
        pours=[pour],
        nets=board_solid.nets,
        polygons=[
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (9.0, 0.0), (9.0, 20.0), (0.0, 20.0)),
                holes_mm=(((2.0, 2.0), (7.0, 2.0), (7.0, 18.0), (2.0, 18.0)),),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((11.0, 0.0), (20.0, 0.0), (20.0, 20.0), (11.0, 20.0)),
                holes_mm=(),
            ),
        ],
        traces=board_solid.traces,
    )

    snap_a = _make_archive_snapshot(board_solid, "1" * 64)
    snap_b = _make_archive_snapshot(board_slotted, "2" * 64)
    assert snap_a["canonical_sha256"] != snap_b["canonical_sha256"]
    diff_arc = compute_semantic_diff(snap_a, snap_b)
    assert diff_arc["summary"]["total_changes"] > 0
    assert len(diff_arc["ecn_items"]) > 0

    # Standalone polygon with only an interior cutout hole added (outer ring identical)
    poly_no_hole = BoardGeometry(
        name="h",
        stackup=stack,
        outline=outline,
        polygons=[
            CopperPolygon(
                "GND", "BottomLayer", ((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)), ()
            )
        ],
    )
    poly_with_hole = BoardGeometry(
        name="h",
        stackup=stack,
        outline=outline,
        polygons=[
            CopperPolygon(
                "GND",
                "BottomLayer",
                ((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)),
                (((8.0, 1.0), (12.0, 1.0), (12.0, 19.0), (8.0, 19.0)),),
            )
        ],
    )
    assert (
        _make_archive_snapshot(poly_no_hole, "3" * 64)["canonical_sha256"]
        != _make_archive_snapshot(poly_with_hole, "4" * 64)["canonical_sha256"]
    )
    diff_hole = compute_semantic_diff(
        snapshot_from_board_geometry(poly_no_hole),
        snapshot_from_board_geometry(poly_with_hole),
    )
    assert diff_hole["summary"]["total_changes"] > 0

    # Rotated custom pad copper_polygons must change canonical_sha256
    p0 = Pad(
        "U1",
        "1",
        "VCC",
        "TopLayer",
        10.0,
        10.0,
        0.6,
        0.6,
        copper_polygons=(
            CopperPolygon("VCC", "TopLayer", ((8.5, 9.7), (11.5, 9.7), (11.5, 10.3), (8.5, 10.3))),
        ),
    )
    p90 = Pad(
        "U1",
        "1",
        "VCC",
        "TopLayer",
        10.0,
        10.0,
        0.6,
        0.6,
        copper_polygons=(
            CopperPolygon("VCC", "TopLayer", ((9.7, 8.5), (10.3, 8.5), (10.3, 11.5), (9.7, 11.5))),
        ),
    )
    b_p0 = BoardGeometry(name="p", stackup=stack, outline=outline, pads=[p0])
    b_p90 = BoardGeometry(name="p", stackup=stack, outline=outline, pads=[p90])
    assert (
        _make_archive_snapshot(b_p0, "a" * 64)["canonical_sha256"]
        != _make_archive_snapshot(b_p90, "b" * 64)["canonical_sha256"]
    )


# ---------------------------------------------------------------------------
# Bug 4: S4 evaluate_constraints checks Pad.copper_polygons for edge & keepout
# ---------------------------------------------------------------------------
def test_bug04_s4_constraints_detect_rotated_polygon_pad_edge_and_keepout_violations() -> None:
    stack = [StackupLayer("TopLayer", 1, "copper", 35e-6)]
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)))
    rot_poly = CopperPolygon(
        net="VCC",
        layer="TopLayer",
        exterior_mm=((9.7, 17.5), (10.3, 17.5), (10.3, 20.5), (9.7, 20.5)),
    )
    pad_90 = Pad(
        refdes="U1",
        pin="1",
        net="VCC",
        layer="TopLayer",
        x_mm=10.0,
        y_mm=18.5,
        width_mm=0.6,
        height_mm=0.6,
        copper_polygons=(rot_poly,),
    )
    board = BoardGeometry(
        name="p",
        stackup=stack,
        outline=outline,
        pads=[pad_90],
        components=[Component("U1", "c1", "TopLayer", 10.0, 15.0)],
        keepouts=[
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((0.0, 19.2), (20.0, 19.2), (20.0, 20.0), (0.0, 20.0)),
                reason="antenna_keepout",
                prohibit_types=("ALL",),
            )
        ],
    )
    viols = evaluate_constraints(
        board, ConstraintsConfig(edge_clearance_mm=0.3, forbidden_keepout_overlap=True)
    )
    rule_ids = {v["rule_id"] for v in viols}
    assert "CONSTRAINT_EDGE_CLEARANCE" in rule_ids
    assert "CONSTRAINT_KEEPOUT_OVERLAP" in rule_ids


# ---------------------------------------------------------------------------
# Bug 5, 6, 7: Metric polarity, attach_physics_diff SI retention, and CI regression catalog
# ---------------------------------------------------------------------------
def test_bug05_compare_metrics_respects_higher_better_margins_and_signed_db() -> None:
    cm = compare_metrics(
        {
            "min_voltage_v": 3.25,
            "max_drop_mv": 50.0,
            "pdn_worst_z_margin_db": 6.0,
            "min_lane_sdd21_db": -3.0,
            "min_lane_eye_height_mv": 180.0,
            "dfm_score": 95,
        },
        {
            "min_voltage_v": 3.20,
            "max_drop_mv": 100.0,
            "pdn_worst_z_margin_db": 1.0,
            "min_lane_sdd21_db": -8.0,
            "min_lane_eye_height_mv": 50.0,
            "dfm_score": 60,
        },
    )
    assert cm["improved_metrics"] == []
    assert set(cm["degraded_metrics"]) == {
        "min_voltage_v",
        "max_drop_mv",
        "pdn_worst_z_margin_db",
        "min_lane_sdd21_db",
        "min_lane_eye_height_mv",
        "dfm_score",
    }


def test_bug06_attach_physics_diff_retains_si_regressions_in_visual_diff() -> None:
    before_scan = {
        "board_name": "revA",
        "rails": [{"net": "VCC", "max_drop_mv": 10.0, "overloaded_vias_count": 0, "health_level": "ok"}],
        "min_lane_sdd21_db": -3.0,
        "max_lane_sdd11_db": -25.0,
        "min_lane_eye_height_mv": 180.0,
        "max_next_pct": 2.0,
    }
    after_scan = {
        "board_name": "revB",
        "rails": [{"net": "VCC", "max_drop_mv": 8.0, "overloaded_vias_count": 0, "health_level": "ok"}],
        "min_lane_sdd21_db": -9.5,
        "max_lane_sdd11_db": -8.0,
        "min_lane_eye_height_mv": 45.0,
        "max_next_pct": 12.0,
    }
    bdiff = compute_board_diff(before_scan, after_scan)
    assert bdiff.verdict == "mixed_regression"

    sem_diff = {
        "summary": {"total_changes": 1, "risk_counts": {"high": 1}},
        "ecn_items": [],
        "bom_diff": {"added": [], "removed": [], "modified": []},
        "placement_diff": [],
        "netlist_diff": {"added_nets": [], "removed_nets": [], "pin_reassignments": []},
        "stackup_diff": {"changed": False, "added_layers": [], "removed_layers": [], "modified_layers": []},
        "layer_diff": {},
        "base_meta": {"canonical_sha256": "aaa"},
        "head_meta": {"canonical_sha256": "bbb"},
    }
    attached = attach_physics_diff(dict(sem_diff), bdiff)
    attr_metrics = {a["metric"]: a["status"] for a in attached["physics_attribution"]}
    assert attr_metrics["min_lane_sdd21_db"] == "regressed"
    assert attr_metrics["max_lane_sdd11_db"] == "regressed"
    assert attr_metrics["min_lane_eye_height_mv"] == "regressed"
    assert attr_metrics["max_next_pct"] == "regressed"

    html = render_visual_diff_html(attached)
    assert "▼ 物理退化" in html
    assert "▲ 物理改善" not in html


def test_bug07_metric_catalog_and_read_gate_classify_ci_and_review_regressions(
    tmp_path: Path,
) -> None:
    assert quality_direction("dfm_score", -35) == "degraded"
    assert quality_direction("dfm_score", +20) == "improved"
    assert quality_direction("electrical_errors", +3) == "degraded"
    assert quality_direction("padcheck_errors", +2) == "degraded"
    assert quality_direction("review.esd_bypass_errors", +1) == "degraded"
    assert quality_direction("review.xtal_proximity_errors", +2) == "degraded"

    repo = HardwareRepo(tmp_path)
    repo.init()
    repo.append_ledger(
        {
            "commit_id": "1" * 64,
            "target": "pr-fast",
            "exit_code": 0,
            "status": "pass",
            "conditions_hash": "cond1",
            "metrics": {
                "dfm_score": 96,
                "electrical_errors": 0,
                "padcheck_errors": 0,
                "assertions_errors": 0,
                "format_audit_errors": 0,
                "review": {"xtal_proximity_errors": 0, "esd_bypass_errors": 0},
            },
        }
    )
    repo.append_ledger(
        {
            "commit_id": "2" * 64,
            "target": "pr-fast",
            "exit_code": 1,
            "status": "fail",
            "conditions_hash": "cond1",
            "metrics": {
                "dfm_score": 52,
                "electrical_errors": 5,
                "padcheck_errors": 3,
                "assertions_errors": 2,
                "format_audit_errors": 1,
                "review": {"xtal_proximity_errors": 2, "esd_bypass_errors": 1},
            },
        }
    )
    reg = read_gate(
        "regression",
        {
            "repo_root": str(tmp_path),
            "commit_id": "2" * 64,
            "base_ref": "1" * 64,
            "target": "pr-fast",
        },
    )
    assert set(reg["degraded"]) == {
        "assertions_errors",
        "dfm_score",
        "electrical_errors",
        "format_audit_errors",
        "padcheck_errors",
        "review.esd_bypass_errors",
        "review.xtal_proximity_errors",
    }

    series = {s["key"]: s for s in _extract_ledger_series(repo.read_ledger(limit=10))}
    assert series["dfm_score"]["polarity"] == "higher_better"
    assert series["dfm_score"]["direction"] == "degraded"
    assert series["electrical_errors"]["polarity"] == "lower_better"
    assert series["electrical_errors"]["direction"] == "degraded"


# ---------------------------------------------------------------------------
# Bug 8, 9, 10: Cache invalidation, impedance stackup_preset, and geometry_hash
# ---------------------------------------------------------------------------
@pytest.mark.integration
def test_bug08_intent_post_invalidates_rail_solves_and_updates_loop_ground() -> None:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="gnd_cache_board",
        stackup=_two_layer_stack(),
        outline=outline,
        nets={
            "VCC": NetInfo("VCC", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
            "AGND": NetInfo("AGND", is_ground=True),
        },
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U1", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 2.0, 5.5, 1.0, 1.0),
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 4.5, 1.0, 1.0),
            Pad("J1", "3", "AGND", "BottomLayer", 2.0, 3.0, 1.0, 1.0),
            Pad("U1", "1", "VCC", "TopLayer", 18.0, 5.5, 1.0, 1.0),
            Pad("U1", "2", "GND", "BottomLayer", 18.0, 4.5, 1.0, 1.0),
            Pad("U1", "3", "AGND", "BottomLayer", 18.0, 3.0, 1.0, 1.0),
        ],
        traces=[
            TraceSegment("VCC", "TopLayer", (2.0, 5.5), (18.0, 5.5), 1.50),
            TraceSegment("GND", "BottomLayer", (2.0, 4.5), (18.0, 4.5), 2.50),
            TraceSegment("AGND", "BottomLayer", (2.0, 3.0), (18.0, 3.0), 0.12),
        ],
    )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VCC",
                nominal_voltage_v=3.3,
                max_current_a=3.0,
                source_refs=["J1"],
                load_refs=["U1"],
            )
        ],
    )
    srv = create_bridge_server("127.0.0.1", 0, enable_worker_isolation=False)
    try:
        entry = CachedBoardEntry(
            board_token="tok_gnd",
            filename="gnd_cache_board.epro2",
            board=board,
            intent=intent,
            geometry_hash=compute_geometry_hash(board),
            intent_source="intent_file",
        )
        srv.board_cache.put(entry)
        _, an1 = _call_bridge_handler(
            srv, "_handle_analyze", {"board_token": "tok_gnd", "net": "VCC", "include_loop_gnd": True}
        )
        assert len(entry.rail_solves) == 1
        bounce_gnd = an1["summary"]["gnd_bounce_mv"]

        _call_bridge_handler(
            srv,
            "_handle_intent_post",
            {
                "board_token": "tok_gnd",
                "save_to_disk": False,
                "intent": {
                    "ground_nets": ["AGND"],
                    "rails": [
                        {
                            "net": "VCC",
                            "nominal_voltage_v": 3.3,
                            "max_current_a": 3.0,
                            "source_refs": ["J1"],
                            "load_refs": ["U1"],
                        }
                    ],
                },
            },
        )
        assert len(entry.rail_solves) == 0

        _, an2 = _call_bridge_handler(
            srv, "_handle_analyze", {"board_token": "tok_gnd", "net": "VCC", "include_loop_gnd": True}
        )
        bounce_agnd = an2["summary"]["gnd_bounce_mv"]
        assert bounce_agnd > bounce_gnd * 5.0
    finally:
        srv.server_close()


@pytest.mark.integration
def test_bug09_impedance_endpoint_applies_intent_stackup_preset() -> None:
    presets_4l = [
        p.preset_id if hasattr(p, "preset_id") else p.id
        for p in list_stackup_presets()
        if getattr(p, "copper_layers", None) == 4 or getattr(p, "layer_count", None) == 4
    ]
    assert presets_4l
    p4 = presets_4l[0]

    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="imp_board",
        stackup=_four_layer_stack(),
        outline=outline,
        nets={"GND": NetInfo("GND", is_ground=True), "USB_DP": NetInfo("USB_DP", is_high_speed=True)},
        polygons=[CopperPolygon("GND", "InnerLayer1", ((0, 0), (20, 0), (20, 10), (0, 10)))],
        traces=[TraceSegment("USB_DP", "TopLayer", (2.0, 5.0), (18.0, 5.0), 0.25)],
    )
    preseted_board = apply_stackup_preset(board, p4)
    assert preseted_board.stackup != board.stackup

    srv = create_bridge_server("127.0.0.1", 0, enable_worker_isolation=False)
    try:
        entry_raw = CachedBoardEntry(
            board_token="tok_imp_raw",
            filename="imp.epro2",
            board=board,
            intent=PowerIntent(),
            geometry_hash=compute_geometry_hash(board),
        )
        entry_preset = CachedBoardEntry(
            board_token="tok_imp_preset",
            filename="imp.epro2",
            board=board,
            intent=PowerIntent(stackup_preset=p4),
            geometry_hash=compute_geometry_hash(board),
        )
        srv.board_cache.put(entry_raw)
        srv.board_cache.put(entry_preset)

        _, res_raw = _call_bridge_handler(srv, "_handle_impedance", {"board_token": "tok_imp_raw"})
        _, res_pre = _call_bridge_handler(srv, "_handle_impedance", {"board_token": "tok_imp_preset"})
        z0_raw = res_raw["single_ended_checks"][0]["z0_ohm"]
        z0_pre = res_pre["single_ended_checks"][0]["z0_ohm"]
        assert abs(z0_raw - z0_pre) > 10.0
    finally:
        srv.server_close()


def test_bug10_compute_geometry_hash_distinguishes_via_fill_arc_mid_and_stackup_tcr() -> None:
    stack = _two_layer_stack()
    v_empty = Via("VCC", 10.0, 5.0, 0.3, 0.6, "TopLayer", "BottomLayer", fill_sigma_s_per_m=0.0)
    v_filled = Via("VCC", 10.0, 5.0, 0.3, 0.6, "TopLayer", "BottomLayer", fill_sigma_s_per_m=5.8e7)
    assert compute_geometry_hash(BoardGeometry(name="b", stackup=stack, vias=[v_empty])) != (
        compute_geometry_hash(BoardGeometry(name="b", stackup=stack, vias=[v_filled]))
    )

    arc_up = TraceSegment(
        "VCC", "TopLayer", (2.0, 5.0), (18.0, 5.0), 0.3,
        is_arc=True, arc_mid_mm=(10.0, 9.0), arc_length_mm=19.8,
    )
    arc_dn = TraceSegment(
        "VCC", "TopLayer", (2.0, 5.0), (18.0, 5.0), 0.3,
        is_arc=True, arc_mid_mm=(10.0, 1.0), arc_length_mm=19.8,
    )
    assert compute_geometry_hash(BoardGeometry(name="b", stackup=stack, traces=[arc_up])) != (
        compute_geometry_hash(BoardGeometry(name="b", stackup=stack, traces=[arc_dn]))
    )

    s_tcr1 = [StackupLayer("TopLayer", 1, "copper", 35e-6, tcr_per_c=0.00393)]
    s_tcr2 = [StackupLayer("TopLayer", 1, "copper", 35e-6, tcr_per_c=0.00010)]
    assert compute_geometry_hash(BoardGeometry(name="b", stackup=s_tcr1)) != (
        compute_geometry_hash(BoardGeometry(name="b", stackup=s_tcr2))
    )

    s_cov1 = stack + [StackupLayer("TopMask", 0, "solder_mask", 25e-6, coverage=1.0)]
    s_cov2 = stack + [StackupLayer("TopMask", 0, "solder_mask", 25e-6, coverage=0.2)]
    assert compute_geometry_hash(BoardGeometry(name="b", stackup=s_cov1)) != (
        compute_geometry_hash(BoardGeometry(name="b", stackup=s_cov2))
    )


# ---------------------------------------------------------------------------
# Bug 11 & 12: Recheck/What-If ambient & thermal_env forwarding, coupled ROI temp, worker parity
# ---------------------------------------------------------------------------
@pytest.mark.integration
def test_bug11_recheck_and_whatif_honor_intent_ambient_thermal_env_and_local_roi_temp() -> None:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="th_bridge_board",
        stackup=_two_layer_stack(),
        outline=outline,
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U1", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 2.0, 5.5, 1.0, 1.0),
            Pad("U1", "1", "VCC", "TopLayer", 18.0, 5.5, 1.0, 1.0),
        ],
        traces=[TraceSegment("VCC", "TopLayer", (2.0, 5.5), (18.0, 5.5), 0.25)],
        polygons=[CopperPolygon("GND", "BottomLayer", ((0, 0), (20, 0), (20, 10), (0, 10)))],
    )
    intent_85 = PowerIntent(
        ambient_temp_c=85.0,
        rails=[
            PowerRailIntent(
                net="VCC",
                nominal_voltage_v=3.3,
                max_current_a=2.0,
                source_refs=["J1"],
                load_refs=["U1"],
            )
        ],
        devices=[DevicePowerIntent(refdes="U1", dissipation_w=0.8)],
    )

    # 1) Coupled local_roi must include before_local_temp_c / after_local_temp_c / delta_local_temp_c
    board_wide = BoardGeometry(
        name="th_bridge_board",
        stackup=board.stackup,
        outline=outline,
        nets=board.nets,
        components=board.components,
        pads=board.pads,
        polygons=board.polygons,
        traces=[TraceSegment("VCC", "TopLayer", (2.0, 5.5), (18.0, 5.5), 1.50)],
    )
    b_bun = run_board_analysis(board, net="VCC", intent=intent_85, dx_mm=0.5, coupled=True)
    a_bun = run_board_analysis(board_wide, net="VCC", intent=intent_85, dx_mm=0.5, coupled=True)
    roi = evaluate_whatif_local_roi(
        b_bun.ir_result,
        a_bun.ir_result,
        [
            {
                "patch_id": "P1",
                "kind": "widen_trace",
                "net": "VCC",
                "layer": "TopLayer",
                "params": {
                    "start_mm": [2.0, 5.5],
                    "end_mm": [18.0, 5.5],
                    "original_width_mm": 0.25,
                    "target_width_mm": 1.50,
                },
            }
        ],
        before_coupled=b_bun.coupled_result,
        after_coupled=a_bun.coupled_result,
    )
    assert roi is not None
    assert "before_local_temp_c" in roi["per_patch"][0]
    assert "after_local_temp_c" in roi["per_patch"][0]
    assert "delta_local_temp_c" in roi["per_patch"][0]

    # 2) Same-board /api/v1/recheck without explicit ambient_temp_c must yield 0.0 delta at 85C!
    srv = create_bridge_server("127.0.0.1", 0, enable_worker_isolation=False)
    try:
        gh = compute_geometry_hash(board)
        srv.board_cache.put(
            CachedBoardEntry("tok_b", "b.epro2", board, intent_85, geometry_hash=gh)
        )
        srv.board_cache.put(
            CachedBoardEntry("tok_a", "b.epro2", board, intent_85, geometry_hash=gh)
        )
        _, rech = _call_bridge_handler(
            srv,
            "_handle_recheck",
            {
                "before_board_token": "tok_b",
                "board_token": "tok_a",
                "net": "VCC",
                "coupled": True,
                "dx_mm": 0.5,
            },
        )
        assert rech["delta"]["peak_temp_c"] == pytest.approx(0.0, abs=1e-3)
        assert rech["delta"]["max_drop_mv"] == pytest.approx(0.0, abs=1e-3)

        # 3) /api/v1/what-if must forward thermal_env & device_thermal_overrides to baseline
        _, an_forced = _call_bridge_handler(
            srv,
            "_handle_analyze",
            {
                "board_token": "tok_a",
                "net": "VCC",
                "coupled": True,
                "dx_mm": 0.5,
                "thermal_env": {"convection": "forced", "airflow_m_per_s": 5.0},
                "device_thermal_overrides": {"U1": {"dissipation_w": 0.1}},
            },
        )
        _, wi_forced = _call_bridge_handler(
            srv,
            "_handle_what_if",
            {
                "board_token": "tok_a",
                "net": "VCC",
                "coupled": True,
                "dx_mm": 0.5,
                "thermal_env": {"convection": "forced", "airflow_m_per_s": 5.0},
                "device_thermal_overrides": {"U1": {"dissipation_w": 0.1}},
                "candidate_vias": [
                    {
                        "net": "VCC",
                        "x_mm": 10.0,
                        "y_mm": 5.5,
                        "drill_mm": 0.3,
                        "pad_mm": 0.6,
                        "start_layer": "TopLayer",
                        "end_layer": "BottomLayer",
                    }
                ],
            },
        )
        assert wi_forced["before"]["peak_temp_c"] == pytest.approx(
            an_forced["summary"]["peak_temp_c"], abs=0.15
        )
    finally:
        srv.server_close()


@pytest.mark.integration
def test_bug12_worker_isolation_heatmap_contract_health_level_and_loop_roi_fallback() -> None:
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)))
    board = BoardGeometry(
        name="worker_board",
        stackup=_two_layer_stack(),
        outline=outline,
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        components=[
            Component("J1", "c1", "TopLayer", 2.0, 5.0),
            Component("U1", "c2", "TopLayer", 18.0, 5.0),
        ],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 2.0, 5.5, 1.0, 1.0),
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 4.5, 1.0, 1.0),
            Pad("U1", "1", "VCC", "TopLayer", 18.0, 5.5, 1.0, 1.0),
            Pad("U1", "2", "GND", "BottomLayer", 18.0, 4.5, 1.0, 1.0),
        ],
        traces=[
            TraceSegment("VCC", "TopLayer", (2.0, 5.5), (18.0, 5.5), 1.0),
            TraceSegment("GND", "BottomLayer", (2.0, 4.5), (18.0, 4.5), 1.0),
        ],
    )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VCC",
                nominal_voltage_v=3.3,
                max_current_a=2.0,
                source_refs=["J1"],
                load_refs=["U1"],
            )
        ],
    )
    srv = create_bridge_server("127.0.0.1", 0, enable_worker_isolation=True)
    try:
        srv.board_cache.put(
            CachedBoardEntry(
                "tok_w",
                "w.epro2",
                board,
                intent,
                geometry_hash=compute_geometry_hash(board),
                intent_source="intent_file",
            )
        )
        # 1) Pure worker call: summary has health_level and heatmaps have full metadata keys
        _, res_w = _call_bridge_handler(
            srv, "_handle_analyze", {"board_token": "tok_w", "net": "VCC", "dx_mm": 0.5}
        )
        assert res_w["summary"]["worker_isolated"] is True
        assert res_w["summary"].get("health_level") in {"ok", "warn", "error"}
        hm0 = res_w["heatmaps"][0]
        for key in (
            "layer_display",
            "orig_shape",
            "downsample",
            "extent_mm",
            "dx_mm_effective",
            "temp_c_null_reason",
        ):
            assert key in hm0

        # 2) Requesting include_loop_gnd=True & roi_zoom=True automatically routes to full solver
        _, res_full = _call_bridge_handler(
            srv,
            "_handle_analyze",
            {
                "board_token": "tok_w",
                "net": "VCC",
                "dx_mm": 0.5,
                "include_loop_gnd": True,
                "roi_zoom": True,
            },
        )
        assert res_full["summary"].get("loop_drop_mv") is not None
        assert res_full.get("roi_refinement") is not None
    finally:
        srv.server_close()


# ---------------------------------------------------------------------------
# Cross-audit extras: Joint synthesis aliases, low_speed_net_pattern, and O(H*T) perf guard
# ---------------------------------------------------------------------------
def test_extra_joint_synthesis_backward_compat_aliases_and_low_speed_filter() -> None:
    cfg = {
        "budget": {"K": 1, "W": 0, "M": 1},
        "weights": {"dc_drop": 1.0, "loss": 0.5, "pdn": 1.0},
        "via_source": "grid",
        "ac": {"band_hz": [1e4, 1e8]},
        "pdn": {"band_hz": [1e5, 3e7], "source_r_mohm": 15.0, "source_l_nh": 1.0},
        "catalog": [{"part": "GRM155R71C104K", "c_nf": 100, "esr_mohm": 15, "esl_nh": 0.4}],
    }
    validate_config(cfg)
    assert cfg["via_source"] == "field"
    assert cfg["weights"]["dc"] == 1.0
    assert cfg["weights"]["loss"] == 0.5
    assert cfg["ac"]["f_min_hz"] == 1e4 and cfg["ac"]["f_max_hz"] == 1e8
    assert cfg["pdn"]["source_r_ohm"] == pytest.approx(0.015)
    assert "GRM155R71C104K" in cfg["catalog"]
    assert cfg["catalog"]["GRM155R71C104K"]["nominal_f"] == pytest.approx(100e-9)
    assert cfg["catalog"]["GRM155R71C104K"]["esr_ohm"] == pytest.approx(0.015)
    assert cfg["catalog"]["GRM155R71C104K"]["esl_h"] == pytest.approx(0.4e-9)

    # Verify PdnSweep directly accepts source_r_mohm
    board = BoardGeometry(
        name="pdn_b",
        stackup=_two_layer_stack(),
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 1.0, 1.0, 1.0, 1.0),
            Pad("U1", "1", "VCC", "TopLayer", 5.0, 1.0, 1.0, 1.0),
        ],
    )
    sweep = PdnSweep(
        board, "VCC", ["J1"], ["U1"], {}, {"band_hz": [1e5, 1e7], "source_r_mohm": 20.0}, None
    )
    res = sweep.evaluate({}, 0.005)
    assert res["peak_ohm"] > 0.02

    # Verify low_speed_net_pattern filters return-path violations
    from eprjphys.patching.generator import PatchGenerationResult
    from eprjphys.server.bridge.findings import _return_violations

    crossings = [
        BoardReturnPathCrossing(
            net="LED_STATUS",
            layer="TopLayer",
            ref_layer="BottomLayer",
            kind=ReturnPathIssueKind.SPLIT_CROSSING,
            start_mm=(1.0, 1.0),
            end_mm=(5.0, 1.0),
            length_mm=4.0,
            trace_width_mm=0.2,
            severity_score=10.0,
            suggested_stitching_via_mm=(3.0, 1.0),
            stitching_net="GND",
            reference_layers_checked=("BottomLayer",),
        ),
        BoardReturnPathCrossing(
            net="USB_DP",
            layer="TopLayer",
            ref_layer="BottomLayer",
            kind=ReturnPathIssueKind.SPLIT_CROSSING,
            start_mm=(1.0, 3.0),
            end_mm=(5.0, 3.0),
            length_mm=4.0,
            trace_width_mm=0.2,
            severity_score=10.0,
            suggested_stitching_via_mm=(3.0, 3.0),
            stitching_net="GND",
            reference_layers_checked=("BottomLayer",),
        ),
    ]
    filtered = _return_violations(
        crossings,
        PatchGenerationResult(),
        rule_overrides={"low_speed_net_pattern": "^(LED_|BTN_)"},
    )
    assert [r["net"] for r in filtered] == ["USB_DP"]


def test_extra_hotspot_merge_vectorized_lookup_exact_equivalence_and_speed() -> None:
    traces = [
        TraceSegment(
            net="VCC",
            layer="TopLayer" if i % 2 == 0 else "BottomLayer",
            start_mm=(float(i % 200), float(i // 200)),
            end_mm=(float(i % 200) + 0.8, float(i // 200) + 0.4),
            width_mm=0.25,
        )
        for i in range(15_000)
    ]
    hotspots = [
        {
            "layer": "TopLayer" if k % 2 == 0 else "BottomLayer",
            "x_mm": float((k * 13) % 200) + 0.3,
            "y_mm": float(((k * 13) // 200) % 75) + 0.2,
            "severity_level": "error" if k % 3 == 0 else "warn",
            "id": f"hs_{k}",
        }
        for k in range(500)
    ]
    # Exact equivalence on sample points vs unindexed _hotspot_trace_key
    for sample in hotspots[:25]:
        expected = _hotspot_trace_key(sample, traces)
        merged_single = _merge_nearby_hotspots([sample], traces)
        assert len(merged_single) == 1
        if expected is not None:
            # A second hotspot on the exact same trace must merge into 1 cluster
            t = traces[expected[1]]
            dup = {
                "layer": t.layer,
                "x_mm": t.end_mm[0],
                "y_mm": t.end_mm[1],
                "severity_level": "warn",
                "id": "dup",
            }
            m2 = _merge_nearby_hotspots([sample, dup], traces, merge_radius_mm=0.01)
            assert len(m2) == 1 and m2[0]["merged_count"] == 2

    t0 = time.perf_counter()
    merged = _merge_nearby_hotspots(hotspots, traces)
    elapsed_s = time.perf_counter() - t0
    assert len(merged) > 0
    assert elapsed_s < 0.8, f"_merge_nearby_hotspots took {elapsed_s:.3f}s on 15k traces x 500 hotspots"
