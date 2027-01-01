"""Integration tests for simultaneous multi-rail PDN wiring in scan_all_rails."""

from __future__ import annotations

import json
import math
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from eprjphys.cli.physics import cmd_scan_rails
from eprjphys.core.intent import DevicePowerIntent, PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.payload import PREC_J
from eprjphys.core.progressive import (
    ProgressiveTracker,
    ThroughputCalibrator,
    estimate_rail_scan_stages,
    progressive_tracker_scope,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.orchestration.bridge_cache import CachedBoardEntry
from eprjphys.orchestration.rail_scan import RailScanItem, scan_all_rails
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.services.power_service import run_power_triage
from eprjphys.solvers import BoardDiscretization, RailSolveSpec, solve_multirail_pdn
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.pdn_multirail import _masked_rail_thermal_peaks
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.ci.context import CiDependencies, CiRunContext, StageRun
from eprjphys.vcs.ci.gates import _evaluate_rail_gates
from eprjphys.vcs.ci.stages.physics import _scan_rails
from eprjphys.vcs.manifest import GatesConfig, ProjectManifest, parse_manifest_dict

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _make_shared_ground_two_rail_board(
    *,
    i_5v: float = 3.0,
    i_3v3: float = 3.0,
    budget_mv: float = 80.0,
    include_disconnected_rail: bool = False,
) -> tuple[BoardGeometry, PowerIntent]:
    """Two rails (+5V, +3V3) sharing a bottlenecked GND return path with 2 small stitching vias."""
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 1.53e-3),
        StackupLayer("BottomLayer", 2, "copper", 35e-6),
    ]
    traces = [
        # +5V rail on TopLayer (x=4..36, y=14)
        TraceSegment("5V", "TopLayer", (4.0, 14.0), (36.0, 14.0), width_mm=2.0),
        # +3V3 rail on TopLayer (x=4..36, y=6)
        TraceSegment("3V3", "TopLayer", (4.0, 6.0), (36.0, 6.0), width_mm=2.0),
        # Shared GND return bottleneck on BottomLayer (narrow 2mm strip, x=4..36, y=10)
        TraceSegment("GND", "BottomLayer", (4.0, 10.0), (36.0, 10.0), width_mm=2.0),
        # TopLayer GND stubs connecting source/load pads to the 2 GND stitching vias
        TraceSegment("GND", "TopLayer", (4.0, 10.0), (6.0, 10.0), width_mm=2.5),
        TraceSegment("GND", "TopLayer", (34.0, 10.0), (36.0, 10.0), width_mm=2.5),
    ]
    vias = [
        # Two small 0.2mm drill GND stitching vias carrying combined return current (I_5V + I_3V3)
        Via("GND", 6.0, 10.0, drill_mm=0.2, pad_mm=0.5, start_layer="TopLayer", end_layer="BottomLayer"),
        Via("GND", 34.0, 10.0, drill_mm=0.2, pad_mm=0.5, start_layer="TopLayer", end_layer="BottomLayer"),
    ]
    pads = [
        # Shared input connector / regulator J1 at x=4
        Pad("J1", "1", "5V", "TopLayer", 4.0, 14.0, 2.0, 2.0),
        Pad("J1", "2", "3V3", "TopLayer", 4.0, 6.0, 2.0, 2.0),
        Pad("J1", "3", "GND", "TopLayer", 4.0, 10.0, 2.0, 2.0),
        # Load U1 on 5V at x=36
        Pad("U1", "1", "5V", "TopLayer", 36.0, 14.0, 2.0, 2.0),
        Pad("U1", "2", "GND", "TopLayer", 36.0, 10.0, 2.0, 2.0),
        # Load U2 on 3V3 at x=36
        Pad("U2", "1", "3V3", "TopLayer", 36.0, 6.0, 2.0, 2.0),
        Pad("U2", "2", "GND", "TopLayer", 36.0, 10.0, 2.0, 2.0),
    ]
    components = [
        Component("J1", "CONN_3", "TopLayer", 4.0, 10.0),
        Component("U1", "IC_5V", "TopLayer", 36.0, 14.0),
        Component("U2", "IC_3V3", "TopLayer", 36.0, 6.0),
    ]
    rails = [
        PowerRailIntent(
            net="5V",
            nominal_voltage_v=5.0,
            max_current_a=i_5v,
            source_refs=["J1"],
            load_refs=["U1"],
            max_ir_drop_mv=budget_mv,
            confirmed=True,
            return_gnd_net="GND",
            budget_explicit=True,
        ),
        PowerRailIntent(
            net="3V3",
            nominal_voltage_v=3.3,
            max_current_a=i_3v3,
            source_refs=["J1"],
            load_refs=["U2"],
            max_ir_drop_mv=budget_mv,
            confirmed=True,
            return_gnd_net="GND",
            budget_explicit=True,
        ),
    ]
    if include_disconnected_rail:
        # Disconnected rail with two pads on separate copper islands -> fails Phase 1
        traces.extend(
            [
                TraceSegment("1V8_BAD", "TopLayer", (4.0, 2.0), (8.0, 2.0), width_mm=1.0),
                TraceSegment("1V8_BAD", "TopLayer", (32.0, 2.0), (36.0, 2.0), width_mm=1.0),
            ]
        )
        pads.extend(
            [
                Pad("J1", "4", "1V8_BAD", "TopLayer", 4.0, 2.0, 1.5, 1.5),
                Pad("U3", "1", "1V8_BAD", "TopLayer", 36.0, 2.0, 1.5, 1.5),
                Pad("U3", "2", "GND", "TopLayer", 36.0, 10.0, 1.5, 1.5),
            ]
        )
        components.append(Component("U3", "IC_1V8", "TopLayer", 36.0, 2.0))
        rails.append(
            PowerRailIntent(
                net="1V8_BAD",
                nominal_voltage_v=1.8,
                max_current_a=1.0,
                source_refs=["J1"],
                load_refs=["U3"],
                max_ir_drop_mv=budget_mv,
                confirmed=True,
                return_gnd_net="GND",
                budget_explicit=True,
            )
        )

    board = BoardGeometry(
        name="two_rail_shared_gnd",
        stackup=stackup,
        traces=traces,
        vias=vias,
        pads=pads,
        components=components,
    )
    intent = PowerIntent(
        rails=rails,
        ground_nets=["GND"],
        devices=[
            DevicePowerIntent(refdes="U1", dissipation_w=0.5),
            DevicePowerIntent(refdes="U2", dissipation_w=0.5),
        ],
    )
    return board, intent


def _make_isolated_ground_domains_board(
    *, i_dgnd_scale: float = 1.0
) -> tuple[BoardGeometry, PowerIntent]:
    """Four rails split across two isolated ground domains: AGND (A1, A2) and DGND (D1, D2)."""
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 1.53e-3),
        StackupLayer("BottomLayer", 2, "copper", 35e-6),
    ]
    polygons = [
        CopperPolygon("AGND", "BottomLayer", _rect(2.0, 2.0, 38.0, 12.0)),
        CopperPolygon("DGND", "BottomLayer", _rect(2.0, 18.0, 38.0, 28.0)),
    ]
    traces = [
        # AGND domain rails
        TraceSegment("AVDD1", "TopLayer", (4.0, 4.0), (36.0, 4.0), width_mm=2.0),
        TraceSegment("AVDD2", "TopLayer", (4.0, 10.0), (36.0, 10.0), width_mm=2.0),
        # DGND domain rails
        TraceSegment("DVDD1", "TopLayer", (4.0, 20.0), (36.0, 20.0), width_mm=2.0),
        TraceSegment("DVDD2", "TopLayer", (4.0, 26.0), (36.0, 26.0), width_mm=2.0),
    ]
    vias = [
        Via("AGND", 4.0, 7.0, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"),
        Via("AGND", 36.0, 7.0, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"),
        Via("DGND", 4.0, 23.0, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"),
        Via("DGND", 36.0, 23.0, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"),
    ]
    pads = [
        # AGND domain pads
        Pad("JA", "1", "AVDD1", "TopLayer", 4.0, 4.0, 2.0, 2.0),
        Pad("JA", "2", "AVDD2", "TopLayer", 4.0, 10.0, 2.0, 2.0),
        Pad("JA", "3", "AGND", "TopLayer", 4.0, 7.0, 2.0, 2.0),
        Pad("UA1", "1", "AVDD1", "TopLayer", 36.0, 4.0, 2.0, 2.0),
        Pad("UA1", "2", "AGND", "TopLayer", 36.0, 7.0, 2.0, 2.0),
        Pad("UA2", "1", "AVDD2", "TopLayer", 36.0, 10.0, 2.0, 2.0),
        Pad("UA2", "2", "AGND", "TopLayer", 36.0, 7.0, 2.0, 2.0),
        # DGND domain pads
        Pad("JD", "1", "DVDD1", "TopLayer", 4.0, 20.0, 2.0, 2.0),
        Pad("JD", "2", "DVDD2", "TopLayer", 4.0, 26.0, 2.0, 2.0),
        Pad("JD", "3", "DGND", "TopLayer", 4.0, 23.0, 2.0, 2.0),
        Pad("UD1", "1", "DVDD1", "TopLayer", 36.0, 20.0, 2.0, 2.0),
        Pad("UD1", "2", "DGND", "TopLayer", 36.0, 23.0, 2.0, 2.0),
        Pad("UD2", "1", "DVDD2", "TopLayer", 36.0, 26.0, 2.0, 2.0),
        Pad("UD2", "2", "DGND", "TopLayer", 36.0, 23.0, 2.0, 2.0),
    ]
    board = BoardGeometry(
        name="isolated_ground_domains",
        stackup=stackup,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
    )
    intent = PowerIntent(
        rails=[
            PowerRailIntent(
                "AVDD1", 3.3, 1.5, ["JA"], ["UA1"], 100.0,
                confirmed=True, return_gnd_net="AGND", budget_explicit=True,
            ),
            PowerRailIntent(
                "AVDD2", 5.0, 1.5, ["JA"], ["UA2"], 100.0,
                confirmed=True, return_gnd_net="AGND", budget_explicit=True,
            ),
            PowerRailIntent(
                "DVDD1", 3.3, 1.0 * i_dgnd_scale, ["JD"], ["UD1"], 100.0,
                confirmed=True, return_gnd_net="DGND", budget_explicit=True,
            ),
            PowerRailIntent(
                "DVDD2", 1.8, 1.0 * i_dgnd_scale, ["JD"], ["UD2"], 100.0,
                confirmed=True, return_gnd_net="DGND", budget_explicit=True,
            ),
        ],
        ground_nets=["AGND", "DGND"],
    )
    return board, intent


def test_scan_all_rails_matches_solve_multirail_pdn_and_exposes_shared_gnd_failures():
    board, intent = _make_shared_ground_two_rail_board(i_5v=3.0, i_3v3=3.0, budget_mv=80.0)
    dx = 0.5

    ref = solve_multirail_pdn(
        board,
        [
            RailSolveSpec("5V", 5.0, 3.0, ("J1",), ("U1",), 80.0, return_net="GND"),
            RailSolveSpec("3V3", 3.3, 3.0, ("J1",), ("U2",), 80.0, return_net="GND"),
        ],
        ground_net="GND",
        include_gnd=True,
        coupled_thermal=False,
        dx_mm=dx,
    )
    report = scan_all_rails(board, intent=intent, dx_mm=dx, coupled=False, include_loop_gnd=True)
    payload = report.to_dict()

    assert report.shared_ground is not None
    assert "shared_ground" in payload
    assert "shared_grounds" in payload
    sg = payload["shared_ground"]
    assert sg["ground_net"] == "GND"
    assert sg["rails"] == ["3V3", "5V"]

    ref_gnd = ref.net_results["GND"]
    ref_gnd_vias = ref.net_via_reports["GND"]
    assert math.isclose(sg["peak_gnd_bounce_mv"], ref_gnd.max_ir_drop_v * 1e3, rel_tol=0.01)
    assert math.isclose(sg["gnd_joule_power_w"], ref_gnd.joule_power_w, rel_tol=0.01)
    assert math.isclose(sg["gnd_via_max_utilization"], ref_gnd_vias.max_utilization, rel_tol=0.01)
    assert sg["gnd_overloaded_vias_count"] == ref_gnd_vias.overloaded_count
    assert sg["gnd_overloaded_vias_count"] >= 2
    assert sg["gnd_via_max_utilization"] > 1.0

    ref_by_net = {r.net: r for r in ref.rail_results}
    for item in report.rails:
        r_ref = ref_by_net[item.net]
        assert item.loop_drop_mv is not None
        assert math.isclose(item.loop_drop_mv, r_ref.loop_ir_drop_v * 1e3, rel_tol=0.01)
        assert item.gnd_net == "GND"
        assert item.gnd_bounce_mv is not None
        assert math.isclose(item.gnd_bounce_mv, ref_gnd.max_ir_drop_v * 1e3, rel_tol=0.01)
        assert item.health_level == "error"
        assert item.component_ground_contributions_mv
        # Cross-rail contribution from the other rail must be nonzero
        other_net = "3V3" if item.net == "5V" else "5V"
        for contribs in item.component_ground_contributions_mv.values():
            assert contribs[other_net] > 0.0
        # precheck and safe_current_envelope preserved
        assert item.precheck
        assert item.safe_current_envelope


def test_kirchhoff_current_superposition_linearity():
    board_1x, intent_1x = _make_shared_ground_two_rail_board(i_5v=1.5, i_3v3=1.5, budget_mv=200.0)
    board_2x, intent_2x = _make_shared_ground_two_rail_board(i_5v=3.0, i_3v3=3.0, budget_mv=200.0)

    r1 = scan_all_rails(board_1x, intent=intent_1x, dx_mm=1.0, coupled=False, include_loop_gnd=True)
    r2 = scan_all_rails(board_2x, intent=intent_2x, dx_mm=1.0, coupled=False, include_loop_gnd=True)

    assert r1.shared_ground is not None and r2.shared_ground is not None
    # Doubling concurrent return current doubles ground bounce and quadruples ground Joule loss.
    assert math.isclose(
        r2.shared_ground.peak_gnd_bounce_mv,
        2.0 * r1.shared_ground.peak_gnd_bounce_mv,
        rel_tol=1e-4,
    )
    assert math.isclose(
        r2.shared_ground.gnd_joule_power_w,
        4.0 * r1.shared_ground.gnd_joule_power_w,
        rel_tol=1e-4,
    )


def test_backward_compatibility_for_loop_gnd_false_and_single_rail():
    board, intent = _make_shared_ground_two_rail_board(i_5v=1.0, i_3v3=1.0, budget_mv=200.0)

    # include_loop_gnd=False: no shared_ground keys at all
    r_no_loop = scan_all_rails(
        board, intent=intent, dx_mm=1.0, coupled=False, include_loop_gnd=False
    )
    d_no_loop = r_no_loop.to_dict()
    assert r_no_loop.shared_ground is None
    assert "shared_ground" not in d_no_loop
    assert "shared_grounds" not in d_no_loop
    for row in d_no_loop["rails"]:
        assert "gnd_bounce_mv" not in row
        assert "component_ground_contributions_mv" not in row
        assert "gnd_via_max_utilization" not in row

    # Single-rail board with include_loop_gnd=True: no shared_ground summary
    single_intent = replace(intent, rails=[intent.rails[0]])
    r_single = scan_all_rails(
        board, intent=single_intent, dx_mm=1.0, coupled=False, include_loop_gnd=True
    )
    d_single = r_single.to_dict()
    assert r_single.shared_ground is None
    assert "shared_ground" not in d_single
    assert len(r_single.rails) == 1
    assert r_single.rails[0].loop_drop_mv is not None


def test_isolated_ground_domains_do_not_cross_inject_current():
    board_1x, intent_1x = _make_isolated_ground_domains_board(i_dgnd_scale=1.0)
    board_3x, intent_3x = _make_isolated_ground_domains_board(i_dgnd_scale=3.0)

    r1 = scan_all_rails(board_1x, intent=intent_1x, dx_mm=1.0, coupled=False, include_loop_gnd=True)
    r3 = scan_all_rails(board_3x, intent=intent_3x, dx_mm=1.0, coupled=False, include_loop_gnd=True)

    sg1 = {g.ground_net: g for g in r1.shared_grounds}
    sg3 = {g.ground_net: g for g in r3.shared_grounds}
    assert set(sg1) == {"AGND", "DGND"}
    assert set(sg3) == {"AGND", "DGND"}
    assert sg1["AGND"].rails == ["AVDD1", "AVDD2"]
    assert sg1["DGND"].rails == ["DVDD1", "DVDD2"]

    # Tripling DGND currents must NOT change AGND ground bounce or Joule power
    assert math.isclose(sg3["AGND"].peak_gnd_bounce_mv, sg1["AGND"].peak_gnd_bounce_mv, rel_tol=1e-6)
    assert math.isclose(sg3["AGND"].gnd_joule_power_w, sg1["AGND"].gnd_joule_power_w, rel_tol=1e-6)
    # DGND ground bounce triples and Joule power scales by 9x
    assert math.isclose(sg3["DGND"].peak_gnd_bounce_mv, 3.0 * sg1["DGND"].peak_gnd_bounce_mv, rel_tol=1e-4)
    assert math.isclose(sg3["DGND"].gnd_joule_power_w, 9.0 * sg1["DGND"].gnd_joule_power_w, rel_tol=1e-4)


def test_disconnected_rail_is_skipped_while_valid_shared_ground_rails_solve_simultaneously():
    board, intent = _make_shared_ground_two_rail_board(
        i_5v=2.0, i_3v3=2.0, budget_mv=80.0, include_disconnected_rail=True
    )
    report = scan_all_rails(board, intent=intent, dx_mm=1.0, coupled=False, include_loop_gnd=True)

    assert "1V8_BAD" in report.skipped_rails
    assert any(env.get("net") == "1V8_BAD" for env in report.skipped_envelopes)
    assert sorted(r.net for r in report.rails) == ["3V3", "5V"]
    assert report.shared_ground is not None
    assert report.shared_ground.ground_net == "GND"
    assert report.shared_ground.rails == ["3V3", "5V"]


def test_coupled_thermal_reflects_quadratic_shared_ground_heating():
    board_low, intent_low = _make_shared_ground_two_rail_board(
        i_5v=1.5, i_3v3=0.1, budget_mv=200.0
    )
    board_both, intent_both = _make_shared_ground_two_rail_board(
        i_5v=1.5, i_3v3=1.5, budget_mv=200.0
    )

    r_low = scan_all_rails(
        board_low, intent=intent_low, dx_mm=1.0, coupled=True, include_loop_gnd=True
    )
    r_both = scan_all_rails(
        board_both, intent=intent_both, dx_mm=1.0, coupled=True, include_loop_gnd=True
    )

    assert r_low.shared_ground is not None
    assert r_both.shared_ground is not None
    assert r_low.shared_ground.peak_temp_rise_c is not None
    assert r_both.shared_ground.peak_temp_rise_c is not None
    assert r_both.rails[0].peak_temp_rise_c is not None
    # Simultaneous (I_1 + I_2)^2 * R ground heating produces higher temp rise & Joule loss
    assert r_both.shared_ground.gnd_joule_power_w > 3.0 * r_low.shared_ground.gnd_joule_power_w
    assert r_both.shared_ground.peak_temp_rise_c > r_low.shared_ground.peak_temp_rise_c


def test_discretization_reuse_and_progressive_updates_and_cancellation():
    board, intent = _make_shared_ground_two_rail_board(i_5v=2.0, i_3v3=2.0, budget_mv=100.0)
    cached_grid = CachedDiscretization(board, 1.0, 500_000)
    seen_rows: list[dict] = []
    tracker = ProgressiveTracker(
        estimate_rail_scan_stages(board, rail_count=2, include_loop_gnd=True),
        calibrator=ThroughputCalibrator(),
    )

    with progressive_tracker_scope(tracker):
        report = scan_all_rails(
            board,
            discretization=cached_grid,
            intent=intent,
            dx_mm=1.0,
            coupled=False,
            include_loop_gnd=True,
            on_rail_done=seen_rows.append,
        )

    assert report.shared_ground is not None
    _, frames = tracker.deltas_since(0)
    item_keys = [f["item_key"] for f in frames]
    assert "shared_ground" in item_keys
    assert any(r.get("gnd_bounce_mv") is not None for r in seen_rows)

    # Also verify plain BoardDiscretization reuse produces identical shared-ground results
    plain_grid = BoardDiscretization(board, 1.0, 500_000)
    report2 = scan_all_rails(
        board, discretization=plain_grid, intent=intent, dx_mm=1.0, include_loop_gnd=True
    )
    assert report2.shared_ground is not None
    assert report2.shared_ground.to_dict() == report.shared_ground.to_dict()
    assert [r.loop_drop_mv for r in report2.rails] == [r.loop_drop_mv for r in report.rails]

    # Cancellation during simultaneous pass raises SolverWorkerError(CANCELLED)
    cancel_tracker = ProgressiveTracker(
        estimate_rail_scan_stages(board, rail_count=2, include_loop_gnd=True),
        calibrator=ThroughputCalibrator(),
    )
    done_count = 0

    def _cancel_after_phase1(_row):
        nonlocal done_count
        done_count += 1
        if done_count >= 2:
            cancel_tracker.cancel_event.set()

    with pytest.raises(SolverWorkerError) as exc, progressive_tracker_scope(cancel_tracker):
        scan_all_rails(
            board,
            intent=intent,
            dx_mm=1.0,
            include_loop_gnd=True,
            on_rail_done=_cancel_after_phase1,
        )
    assert exc.value.error_code == "CANCELLED"


def test_cli_mcp_and_ci_gates_surface_simultaneous_shared_ground_results(monkeypatch):
    board, intent = _make_shared_ground_two_rail_board(i_5v=3.0, i_3v3=3.0, budget_mv=80.0)

    def _scan_with_intent(board_or_path, **kwargs):
        kwargs["intent"] = intent
        kwargs.pop("intent_path", None)
        return scan_all_rails(board, **kwargs)

    # 1. CLI cmd_scan_rails
    cli_out = cmd_scan_rails(
        Path("dummy.epro2"),
        dx_mm=1.0,
        include_loop_gnd=True,
        resolve=lambda name: _scan_with_intent if name == "scan_all_rails" else None,
    )
    assert "shared_ground" in cli_out
    assert cli_out["shared_ground"]["ground_net"] == "GND"
    assert cli_out["shared_ground"]["gnd_overloaded_vias_count"] >= 2
    assert all(r["health_level"] == "error" for r in cli_out["rails"])

    # 2. MCP run_power_triage
    import eprjphys.services.power_service as power_svc

    monkeypatch.setattr(power_svc.pipeline, "scan_all_rails", _scan_with_intent)
    mcp_out = run_power_triage(Path("dummy.epro2"), dx_mm=1.0, include_loop_gnd=True)
    assert "shared_ground" in mcp_out
    assert mcp_out["shared_ground"]["ground_net"] == "GND"
    assert mcp_out["shared_ground"]["gnd_overloaded_vias_count"] >= 2

    # 3. CI manifest + physics stage + _evaluate_rail_gates
    manifest = parse_manifest_dict(
        {
            "targets": {
                "loop-gnd-ci": {
                    "stages": ["physics"],
                    "dx_mm": 1.0,
                    "coupled": False,
                    "include_loop_gnd": True,
                }
            }
        }
    )
    target_cfg = manifest.targets["loop-gnd-ci"]
    assert target_cfg.include_loop_gnd is True
    assert target_cfg.to_dict()["include_loop_gnd"] is True

    called_kwargs: dict = {}

    def _ci_scan(b, **kwargs):
        called_kwargs.update(kwargs)
        kwargs["intent"] = intent
        kwargs.pop("intent_path", None)
        return scan_all_rails(b, **kwargs)

    ctx = CiRunContext(
        deps=CiDependencies(
            load_board=lambda *a, **k: board,
            scan_all_rails=_ci_scan,
            run_impedance_scan=lambda *a, **k: {},
            run_board_diff=lambda *a, **k: {},
            inspect_lceda_cli=lambda: None,
            lceda_cli_adapter=lambda *a, **k: None,
        ),
        board_path=Path("dummy.epro2"),
        manifest=ProjectManifest(gates=GatesConfig(max_ir_drop_mv=80.0)),
        manifest_path=None,
        target_cfg=target_cfg,
        source_sha256="0" * 64,
        rules={},
        layout_limits={},
        layout_stage="S3:physics",
    )
    stage = StageRun(id="S3:physics", name="physics", progress=lambda *a, **k: None)
    _scan_rails(ctx, stage, board)

    assert called_kwargs.get("include_loop_gnd") is True
    rule_ids = {f["rule_id"] for f in stage.findings}
    assert "GATE_MAX_IR_DROP_MV" in rule_ids
    assert "GATE_SHARED_GND_VIA_OVERLOAD" in rule_ids
    assert stage.metrics["shared_gnd_overloaded_vias_count"] >= 2
    assert stage.metrics["shared_gnd_bounce_mv"] > 0.0
    assert stage.metrics["worst_loop_drop_mv"] > 80.0

    # Also verify _evaluate_rail_gates directly when loop_drop_mv is absent (backward compat)
    report_no_loop = scan_all_rails(board, intent=intent, dx_mm=1.0, include_loop_gnd=False)
    _, metrics_no_loop = _evaluate_rail_gates(
        report_no_loop, GatesConfig(max_ir_drop_mv=200.0), "S3:physics"
    )
    assert "shared_gnd_bounce_mv" not in metrics_no_loop
    assert "worst_loop_drop_mv" not in metrics_no_loop


def test_http_scan_rails_endpoint_surfaces_shared_ground_and_reuses_grid():
    board, intent = _make_shared_ground_two_rail_board(i_5v=3.0, i_3v3=3.0, budget_mv=80.0)
    server = BridgeServer(("127.0.0.1", 0))
    host, port = server.server_address[:2]
    token = "tok_multirail_gnd"
    entry = CachedBoardEntry(
        board_token=token,
        filename=board.name,
        board=board,
        intent=intent,
        draft_intent=intent,
        intent_source="intent_file",
    )
    server.board_cache._entries[token] = entry
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        req = urllib.request.Request(
            f"http://{host}:{port}/api/v1/scan-rails",
            data=json.dumps(
                {"board_token": token, "dx_mm": 1.0, "include_loop_gnd": True}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        assert "shared_ground" in payload
        assert payload["shared_ground"]["ground_net"] == "GND"
        assert payload["shared_ground"]["gnd_overloaded_vias_count"] >= 2
        assert all(r["health_level"] == "error" for r in payload["rails"])
        assert all("gnd_bounce_mv" in r for r in payload["rails"])
        # Shared discretization was cached on the entry
        assert len(entry.discretizations) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_rail_scan_item_peak_j_optional_default_and_quantization():
    base_kwargs = dict(
        rank=1,
        net="5V",
        health_level="ok",
        severity_score=0.2,
        nominal_voltage_v=5.0,
        current_a=1.0,
        max_drop_mv=10.0,
        max_drop_limit_mv=250.0,
        ir_drop_ratio=0.04,
        voltage_drop_pct=0.2,
        peak_temp_c=None,
        peak_temp_rise_c=None,
        via_max_utilization=0.1,
        overloaded_vias_count=0,
        source_refs=["J1"],
        sink_refs=["U1"],
    )
    item_default = RailScanItem(**base_kwargs)
    assert item_default.peak_j_a_per_mm2 is None
    assert "peak_j_a_per_mm2" not in item_default.to_dict()

    item_with_j = RailScanItem(**base_kwargs, peak_j_a_per_mm2=12.34567)
    d = item_with_j.to_dict()
    assert "peak_j_a_per_mm2" in d
    assert d["peak_j_a_per_mm2"] == round(12.34567, PREC_J)
    assert PREC_J == 3


def test_scan_all_rails_emits_peak_j_in_deltas_final_report_and_shared_ground():
    board, intent = _make_shared_ground_two_rail_board(i_5v=2.0, i_3v3=1.5, budget_mv=80.0)
    tracker = ProgressiveTracker(
        estimate_rail_scan_stages(board, rail_count=2, include_loop_gnd=True),
        calibrator=ThroughputCalibrator(),
    )
    callback_rows: list[dict] = []

    with progressive_tracker_scope(tracker):
        report = scan_all_rails(
            board,
            intent=intent,
            dx_mm=1.0,
            include_loop_gnd=True,
            on_rail_done=callback_rows.append,
        )

    # Phase 1 emits 2 rails and Phase 2 (shared-ground pass) re-emits the 2 updated rails.
    assert len(callback_rows) == 4
    delta_by_net: dict[str, float] = {}
    for row in callback_rows:
        assert "peak_j_a_per_mm2" in row
        val = row["peak_j_a_per_mm2"]
        assert isinstance(val, float) and math.isfinite(val) and val > 0.0
        assert val == round(val, PREC_J)
        if row["net"] in delta_by_net:
            assert val == delta_by_net[row["net"]]
        else:
            delta_by_net[row["net"]] = val
    assert set(delta_by_net) == {"5V", "3V3"}

    _, deltas = tracker.deltas_since(0)
    rail_item_deltas = [d for d in deltas if d.get("item_key") == "rail_item"]
    assert len(rail_item_deltas) >= 2
    for delta in rail_item_deltas:
        rail_payload = delta["patch"]["rail"]
        assert rail_payload["peak_j_a_per_mm2"] == delta_by_net[rail_payload["net"]]

    # Shared-ground pass mutates RailScanItem in place and must preserve peak_j_a_per_mm2
    assert report.shared_ground is not None
    report_dict = report.to_dict()
    assert len(report_dict["rails"]) == 2
    for rail_row in report_dict["rails"]:
        assert "peak_j_a_per_mm2" in rail_row
        assert rail_row["peak_j_a_per_mm2"] == delta_by_net[rail_row["net"]]
        assert "gnd_bounce_mv" in rail_row


def test_http_scan_rails_peak_j_matches_analyze_endpoint():
    board, intent = _make_shared_ground_two_rail_board(i_5v=2.0, i_3v3=1.5, budget_mv=80.0)
    server = BridgeServer(("127.0.0.1", 0))
    host, port = server.server_address[:2]
    token = "tok_peak_j_equiv"
    entry = CachedBoardEntry(
        board_token=token,
        filename=board.name,
        board=board,
        intent=intent,
        draft_intent=intent,
        intent_source="intent_file",
    )
    server.board_cache._entries[token] = entry
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def _post_json(path: str, body: dict) -> dict:
            req = urllib.request.Request(
                f"http://{host}:{port}{path}",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        scan_payload = _post_json(
            "/api/v1/scan-rails",
            {"board_token": token, "dx_mm": 1.0, "coupled": False, "include_loop_gnd": False},
        )
        assert scan_payload["ok"] is True
        assert len(scan_payload["rails"]) == 2
        for rail_row in scan_payload["rails"]:
            assert "peak_j_a_per_mm2" in rail_row
            scan_j = rail_row["peak_j_a_per_mm2"]
            assert isinstance(scan_j, (int, float)) and math.isfinite(scan_j) and scan_j > 0.0
            assert scan_j == round(scan_j, PREC_J)

            analyze_payload = _post_json(
                "/api/v1/analyze",
                {
                    "board_token": token,
                    "net": rail_row["net"],
                    "voltage_v": rail_row["nominal_voltage_v"],
                    "current_a": rail_row["current_a"],
                    "dx_mm": 1.0,
                    "coupled": False,
                    "include_loop_gnd": False,
                    "skip_return_path": True,
                    "skip_board_audits": True,
                    "top_n": 1,
                },
            )
            assert analyze_payload["ok"] is True
            assert scan_j == analyze_payload["summary"]["peak_j_a_per_mm2"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _make_hot_and_cool_shared_ground_board() -> tuple[BoardGeometry, PowerIntent]:
    """Two rails sharing a solid GND plane: hot 6.0 A 5V_HIGH and cool 0.05 A 3V3_LOW."""
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 35e-6),
        StackupLayer("Core", 1, "dielectric", 1.53e-3),
        StackupLayer("BottomLayer", 2, "copper", 35e-6),
    ]
    polygons = [
        CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 60.0, 40.0)),
    ]
    traces = [
        # Narrow 0.75 mm 5V_HIGH trace carrying 6.0 A -> strong Joule heating (>40 K rise)
        TraceSegment("5V_HIGH", "TopLayer", (6.0, 32.0), (54.0, 32.0), width_mm=0.75),
        # Physically separated 3V3_LOW trace carrying 0.05 A -> negligible self-heating
        TraceSegment("3V3_LOW", "TopLayer", (6.0, 8.0), (54.0, 8.0), width_mm=2.0),
    ]
    # Ample GND vias at J1, U_HOT, and U_COOL so GND vias are not overloaded
    vias = [
        Via("GND", 6.0, 20.0 + dy, drill_mm=0.6, pad_mm=1.0, start_layer="TopLayer", end_layer="BottomLayer")
        for dy in (-2.0, -1.0, 0.0, 1.0, 2.0)
    ] + [
        Via("GND", 54.0, 28.0 + dy, drill_mm=0.6, pad_mm=1.0, start_layer="TopLayer", end_layer="BottomLayer")
        for dy in (-1.5, -0.5, 0.5, 1.5)
    ] + [
        Via("GND", 54.0, 12.0 + dy, drill_mm=0.6, pad_mm=1.0, start_layer="TopLayer", end_layer="BottomLayer")
        for dy in (-0.5, 0.5)
    ]
    pads = [
        Pad("J1", "1", "5V_HIGH", "TopLayer", 6.0, 32.0, 2.0, 2.0),
        Pad("J1", "2", "3V3_LOW", "TopLayer", 6.0, 8.0, 2.0, 2.0),
        Pad("J1", "3", "GND", "TopLayer", 6.0, 20.0, 2.5, 6.0),
        Pad("U_HOT", "1", "5V_HIGH", "TopLayer", 54.0, 32.0, 2.0, 2.0),
        Pad("U_HOT", "2", "GND", "TopLayer", 54.0, 28.0, 2.5, 5.0),
        Pad("U_COOL", "1", "3V3_LOW", "TopLayer", 54.0, 8.0, 2.0, 2.0),
        Pad("U_COOL", "2", "GND", "TopLayer", 54.0, 12.0, 2.5, 3.0),
    ]
    components = [
        Component("J1", "CONN_3", "TopLayer", 6.0, 20.0),
        Component("U_HOT", "IC_5V", "TopLayer", 54.0, 32.0),
        Component("U_COOL", "IC_3V3", "TopLayer", 54.0, 8.0),
    ]
    board = BoardGeometry(
        name="hot_and_cool_shared_gnd",
        stackup=stackup,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
    )
    board.components = components
    intent = PowerIntent(
        rails=[
            PowerRailIntent(
                net="5V_HIGH",
                nominal_voltage_v=5.0,
                max_current_a=6.0,
                source_refs=["J1"],
                load_refs=["U_HOT"],
                max_ir_drop_mv=500.0,
                confirmed=True,
                return_gnd_net="GND",
                budget_explicit=True,
            ),
            PowerRailIntent(
                net="3V3_LOW",
                nominal_voltage_v=3.3,
                max_current_a=0.05,
                source_refs=["J1"],
                load_refs=["U_COOL"],
                max_ir_drop_mv=100.0,
                confirmed=True,
                return_gnd_net="GND",
                budget_explicit=True,
            ),
        ],
        ground_nets=["GND"],
    )
    return board, intent


def test_cool_sibling_rail_uses_local_masked_thermal_peak_and_passes_gates():
    board, intent = _make_hot_and_cool_shared_ground_board()

    report = scan_all_rails(
        board,
        intent=intent,
        dx_mm=1.0,
        coupled=True,
        include_loop_gnd=True,
    )

    assert report.shared_ground is not None
    by_net = {r.net: r for r in report.rails}
    hot = by_net["5V_HIGH"]
    cool = by_net["3V3_LOW"]

    assert hot.peak_temp_rise_c is not None
    assert cool.peak_temp_rise_c is not None
    assert report.shared_ground.peak_temp_rise_c is not None
    assert report.shared_ground.peak_temp_c is not None

    # Hot rail drives the board thermal peak and fails health; cool sibling stays ok.
    assert hot.peak_temp_rise_c >= 40.0
    assert hot.health_level == "error"
    assert cool.peak_temp_rise_c < 20.0
    assert cool.peak_temp_rise_c < hot.peak_temp_rise_c
    assert cool.health_level == "ok"
    # SharedGroundSummary preserves board-wide peak temperature.
    assert report.shared_ground.peak_temp_rise_c >= hot.peak_temp_rise_c - 1e-6

    # CI thermal gate fails the hot rail and emits no thermal finding for the cool rail.
    findings, _metrics = _evaluate_rail_gates(
        report,
        GatesConfig(max_temp_rise_c=30.0),
        "S3:physics",
    )
    temp_findings = [f for f in findings if f["rule_id"] == "GATE_MAX_TEMP_RISE_C"]
    assert [f["net"] for f in temp_findings] == ["5V_HIGH"]


def test_solve_multirail_pdn_populates_per_rail_masked_thermal_peaks():
    board, _ = _make_hot_and_cool_shared_ground_board()
    specs = [
        RailSolveSpec("5V_HIGH", 5.0, 6.0, ("J1",), ("U_HOT",), 500.0, return_net="GND"),
        RailSolveSpec("3V3_LOW", 3.3, 0.05, ("J1",), ("U_COOL",), 100.0, return_net="GND"),
    ]

    coupled = solve_multirail_pdn(
        board,
        specs,
        ground_net="GND",
        include_gnd=True,
        coupled_thermal=True,
        dx_mm=1.0,
    )
    assert coupled.thermal_result is not None
    assert coupled.peak_temp_c is not None
    assert coupled.board_peak_temp_c == coupled.peak_temp_c

    by_net = {r.net: r for r in coupled.rail_results}
    for net, rloop in by_net.items():
        mask = coupled.net_results[net].copper_mask
        expected_temp = float(np.max(coupled.thermal_result.temperature_c[mask]))
        expected_rise = float(np.max(coupled.thermal_result.temp_rise_c[mask]))
        assert rloop.peak_temp_c == pytest.approx(expected_temp)
        assert rloop.peak_temp_rise_c == pytest.approx(expected_rise)

    assert by_net["3V3_LOW"].peak_temp_rise_c is not None
    assert by_net["5V_HIGH"].peak_temp_rise_c is not None
    assert by_net["3V3_LOW"].peak_temp_rise_c < by_net["5V_HIGH"].peak_temp_rise_c

    uncoupled = solve_multirail_pdn(
        board,
        specs,
        ground_net="GND",
        include_gnd=True,
        coupled_thermal=False,
        dx_mm=1.0,
    )
    assert uncoupled.thermal_result is None
    assert uncoupled.peak_temp_c is None
    assert uncoupled.board_peak_temp_c is None
    assert uncoupled.peak_temp_rise_c is None
    for rloop in uncoupled.rail_results:
        assert rloop.peak_temp_c is None
        assert rloop.peak_temp_rise_c is None


def test_masked_rail_thermal_peaks_handles_invalid_masks_and_missing_thermal():
    class _DummyThermal:
        def __init__(self, temp: np.ndarray, rise: np.ndarray) -> None:
            self.temperature_c = temp
            self.temp_rise_c = rise

    mask = np.zeros((2, 3, 4), dtype=bool)
    temp = np.full((2, 3, 4), 50.0)
    rise = np.full((2, 3, 4), 25.0)
    th = _DummyThermal(temp, rise)

    # None thermal_result
    assert _masked_rail_thermal_peaks(mask, None) == (None, None)
    # Empty copper_mask
    assert _masked_rail_thermal_peaks(mask, th) == (None, None)
    # Shape mismatch
    assert _masked_rail_thermal_peaks(np.ones((1, 3, 4), dtype=bool), th) == (None, None)
    # Non-finite values only inside copper_mask
    mask[0, 1, 2] = True
    nan_th = _DummyThermal(np.full((2, 3, 4), np.nan), np.full((2, 3, 4), np.inf))
    assert _masked_rail_thermal_peaks(mask, nan_th) == (None, None)
