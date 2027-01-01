"""Safe current envelope analytical/numerical invariants and MCP/CLI integration checks."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, replace

import numpy as np
import pytest

from _demo_board_helpers import find_header_connectors, find_power_rails
from conftest import McpSyncTestClient, assert_seal_valid
from eprjphys.cli.main import main as cli_main
from eprjphys.core.dc_precheck import (
    EnvelopePolicy,
    EnvelopeSpec,
    envelope_spec,
    most_valuable_question,
    resolve_precheck,
)
from eprjphys.core.intent import PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.demo import demo_board_path
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.solvers.current_sensitivity import unit_response
from eprjphys.solvers.dc_ir_core import CachedDCIRModel
from eprjphys.solvers.envelope_limits import Capacity
from eprjphys.solvers.safe_current_envelope import solve_safe_current_envelope
from eprjphys.solvers.via_check import via_rated_current_a

# ===========================================================================
# Source: test_safe_current_envelope.py
# ===========================================================================


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    for variable in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(variable, raising=False)
    reset_default_tracker()
    yield
    reset_default_tracker()


def _coupon(*, narrow=0.15, branch=False, via=False, ground=False, plane=False):
    board = BoardGeometry(
        "coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, material="FR4"),
            StackupLayer("Bottom", 2, "copper", 35e-6),
        ],
    )
    board.pads.append(Pad("J1", "1", "VDD", "Top", 0, 0, 1, 1))
    if branch:
        board.pads.extend(
            [
                Pad("U1", "1", "VDD", "Top", 4, 7, 1, 1),
                Pad("H5", "1", "VDD", "Top", 12, 0, 1, 1),
                Pad("H5", "2", "GND", "Top", 12, 2, 1, 1),
                Pad("J1", "2", "GND", "Top", 0, 2, 1, 1),
                Pad("U1", "2", "GND", "Top", 4, 9, 1, 1),
            ]
        )
        board.traces.extend(
            [
                TraceSegment("VDD", "Top", (0, 0), (4, 0), 1.0),
                TraceSegment("VDD", "Top", (4, 0), (4, 7), 0.8),
                TraceSegment("VDD", "Top", (4, 0), (12, 0), narrow),
            ]
        )
    else:
        layer = "Bottom" if via else "Top"
        board.pads.append(Pad("U1", "1", "VDD", layer, 10, 0, 1, 1))
        if plane:
            d = narrow / 2
            edge = [(-1, -1), (3, -1), (3, -d), (7, -d), (7, -1), (11, -1)]
            outline = edge + [(x, -y) for x, y in reversed(edge)] + [edge[0]]
            board.polygons.append(CopperPolygon("VDD", "Top", tuple(outline)))
        else:
            board.traces.extend(
                [
                    TraceSegment("VDD", "Top", (0, 0), (5, 0), 1.6),
                    TraceSegment("VDD", layer, (5, 0), (10, 0), narrow),
                ]
            )
        if via:
            board.vias.append(Via("VDD", 5, 0, 0.15, 0.5, "Top", "Bottom"))
        if ground:
            board.pads.extend(
                [
                    Pad("J1", "2", "GND", "Bottom", 0, -2, 1, 1),
                    Pad("U1", "2", "GND", "Bottom", 10, -2, 1, 1),
                ]
            )
            board.traces.append(TraceSegment("GND", "Bottom", (0, -2), (10, -2), 0.2))
    return board


def _request(
    board,
    *,
    budget=500,
    voltage=3.3,
    pct=None,
    current=None,
    loads=("U1",),
    optional=(),
    currents=None,
    weights=None,
    supply_limit=None,
    load_limits=None,
    roles="intent",
    **options,
):
    rail = PowerRailIntent(
        "VDD",
        nominal_voltage_v=voltage,
        source_refs=["J1"],
        load_refs=list(loads),
        optional_load_refs=list(optional),
        role_source=roles,
        supply_limit_a=supply_limit,
        load_limits_a=load_limits or {},
    )
    plan = resolve_precheck(
        rail,
        voltage_v=voltage,
        current_a=current,
        sink_currents=currents,
        sink_weights=weights,
        temp_c=25,
        source_refs=["J1"],
        sink_refs=loads,
        budget_mv=budget,
        warn_pct=pct,
    )
    return envelope_spec(
        board,
        rail,
        plan,
        net="VDD",
        source_refs=["J1"],
        sink_refs=loads,
        sink_currents=currents,
        sink_weights=weights,
        **options,
    )


def _solve(board, **kwargs):
    result = solve_safe_current_envelope(board, _request(board, **kwargs))
    json.dumps(result, allow_nan=False)
    return result


def _outer(width, rise=20):
    return math.sqrt(rise * (width / 0.0254) ** 1.15 * (0.035 / 0.0254) / 215.3)


@pytest.mark.numerical
def test_signed_basis_matches_independent_dc_solve_and_energy():
    board = _coupon(branch=True)
    spec = _request(board, optional=["H5"])
    op = unit_response(board, spec, "VDD", 0.25)
    assert op.diagnostics["factorizations"] == 1 and op.diagnostics["unit_solves"] == 2
    assert op.diagnostics["max_kcl_residual_a"] < 1e-9
    assert op.diagnostics["max_source_error_a"] < 1e-9
    assert op.diagnostics["max_power_error"] < 1e-9
    np.testing.assert_allclose(op.transfer_mohm, op.transfer_mohm.T, atol=1e-9)
    assert min(np.linalg.eigvalsh(op.transfer_mohm)) > 0
    # Direct forward DC solvers are independent of the new RHS and LU implementation.
    x = np.array([0.19, 0.37])
    for scale in (1.0, 2.0, 0.25):
        actual = CachedDCIRModel.from_board(
            board,
            "VDD",
            source_refs=spec.sources,
            sink_refs=spec.loads,
            total_current_a=scale * x.sum(),
            sink_currents=dict(zip(spec.loads, x * scale, strict=True)),
            dx_mm=0.25,
            dy_mm=0.25,
        ).solve_with_temperature(25)
        np.testing.assert_allclose(
            [actual.component_ir_drops_mv[r] for r in spec.loads],
            scale * (op.transfer_mohm @ x),
            rtol=1e-7,
        )
        assert actual.joule_power_w == pytest.approx(
            scale**2 * (x @ op.transfer_mohm @ x) / 1000, rel=1e-7
        )
    shared = (op.sections.x_mm > 1) & (op.sections.x_mm < 3) & (op.sections.width_mm == 1)
    assert shared.any()
    np.testing.assert_allclose(op.copper[shared] @ x, x.sum(), atol=1e-9)


@pytest.mark.numerical
def test_drop_budget_percentage_explicit_priority_and_cold_temperature():
    board = _coupon(narrow=1.5)
    for percent in (3, 5):
        report = _solve(board, budget=None, pct=percent)
        assert report["limits"]["budget_mv"] == pytest.approx(3.3 * percent * 10)
        assert report["limits"]["budget_source"] == "drop_warn_pct"
    result = _solve(board, budget=1, pct=3)
    row = result["branches"][0]
    assert row["limiter"] == "drop" and row["i_via_a"] is None
    assert row["i_max_a"] * row["drop_mv_per_a"] == pytest.approx(1)
    assert row["i_max_a"] == pytest.approx(1 / result["transfer_mohm"]["matrix"][0][0])
    assert row["i_drop_a"] < row["i_thermal_neck_a"]
    assert row["fix_for_2x"]["max_path_mohm"] == pytest.approx(row["drop_mv_per_a"] / 2)
    assert _solve(board, budget=2)["branches"][0]["i_max_a"] == pytest.approx(2 * row["i_max_a"])


@pytest.mark.numerical
@pytest.mark.parametrize("plane", [False, True])
def test_narrow_trace_or_pour_locates_exact_physical_cut_and_correct_inverse(plane):
    board = _coupon(plane=plane)
    report = _solve(board)
    row = report["branches"][0]
    assert row["limiter"] == "thermal_neck"
    assert row["i_max_a"] == pytest.approx(_outer(0.15), rel=1e-9)
    point = row["bottleneck"]
    assert point["width_mm"] == pytest.approx(0.15) and point["layer"] == "Top"
    assert (3 <= point["x_mm"] <= 7) if plane else (5 < point["x_mm"] < 10)
    assert point["rise_c"] == pytest.approx(20)
    assert point["density_a_mm2"] == pytest.approx(row["i_max_a"] / (0.035 * 0.15))
    fix = row["fix_for_2x"]
    assert _outer(fix["min_width_mm"] - 0.001) < fix["target_a"] <= _outer(fix["min_width_mm"])
    assert "0.150 mm" in row["summary_zh"] and "复算" in fix["action_zh"]
    more = _solve(board, policy=EnvelopePolicy(max_trace_rise_c=30))
    assert more["branches"][0]["i_max_a"] == pytest.approx(_outer(0.15, 30))
    restricted = _solve(board, policy=EnvelopePolicy(max_density_a_mm2=80))["branches"][0]
    assert restricted["i_max_a"] == pytest.approx(80 * 0.035 * 0.15)
    assert restricted["fix_for_2x"]["min_width_mm"] == pytest.approx(0.3)
    assert "电流密度" in restricted["summary_zh"] and restricted["bottleneck"]["rise_c"] < 20


@pytest.mark.numerical
def test_single_barrel_flux_and_limiting_mechanism_switch():
    board = _coupon(narrow=1.5, via=True)
    spec = _request(board)
    op = unit_response(board, spec, "VDD", 0.25)
    np.testing.assert_allclose(op.via, [[1]], atol=1e-9)
    result = _solve(board)["branches"][0]
    assert result["limiter"] == "via"
    assert result["i_max_a"] == pytest.approx(via_rated_current_a(0.15), rel=1e-9)
    assert result["i_via_a"] < min(result["i_drop_a"], result["i_thermal_neck_a"])
    point = result["bottleneck"]
    assert point["x_mm"] == 5 and point["drill_mm"] == 0.15 and point["rise_c"] == pytest.approx(10)
    assert point["via_id"] == "V1" and point["layer"] == "Top→Bottom"
    assert result["fix_for_2x"]["min_parallel_vias"] == 2
    assert result["fix_for_2x"]["add_vias"] == 1
    assert _solve(board, budget=1)["branches"][0]["limiter"] == "drop"
    assert _solve(_coupon(via=True, narrow=0.05))["branches"][0]["limiter"] == "thermal_neck"
    rise = _solve(board, policy=EnvelopePolicy(max_via_rise_c=20))
    assert rise["branches"][0]["i_max_a"] == pytest.approx(via_rated_current_a(0.15, 20e-6, 20))


@pytest.mark.numerical
def test_gnd_is_a_real_leg_not_a_scalar_margin_and_no_nearest_pad_substitution():
    board = _coupon(narrow=1.6, ground=True)
    plain = _solve(board)
    loop = _solve(board, include_loop_gnd=True)
    row = loop["branches"][0]
    assert loop["path"] == "loop" and loop["gnd_net"] == "GND"
    assert row["bottleneck"]["net"] == "GND"
    assert row["i_max_a"] == pytest.approx(_outer(0.2))
    assert row["i_max_a"] < plain["branches"][0]["i_max_a"]
    ret = unit_response(board, _request(board), "GND", 0.5)
    assert row["drop_mv_per_a"] == pytest.approx(
        plain["branches"][0]["drop_mv_per_a"] + ret.transfer_mohm[0, 0]
    )
    board.pads[-1] = replace(board.pads[-1], refdes="U99")
    missing = _solve(board, include_loop_gnd=True, gnd_net="GND")
    assert missing["branches"][0]["status"] == "missing_pad"
    assert missing["branches"][0]["i_max_a"] is None and not missing["question"]


@pytest.mark.numerical
def test_worst_case_and_optimal_split_bound_all_feasible_distributions():
    board = _coupon(branch=True)
    report = _solve(board, optional=["H5"])
    assert report["operating_current_a"] is None and not report["signoff"]
    allocation = report["allocation"]
    worst, nominal, best = [allocation[key] for key in ("worst_case", "nominal", "best_case")]
    assert worst["i_max_a"] == pytest.approx(_outer(0.15))
    assert nominal["i_max_a"] == pytest.approx(_outer(0.8))
    assert not nominal["is_operating_assumption"] and nominal["fractions"] == {"U1": 1.0}
    assert allocation["external_full"] == [worst]
    assert best["i_max_a"] == pytest.approx(_outer(1.0))
    assert best["i_max_a"] < nominal["i_max_a"] + worst["i_max_a"]
    shared = allocation["shared_bottleneck"]
    assert shared["width_mm"] == pytest.approx(1.0) and shared["x_mm"] < 4
    assert shared["transfer_mohm"] == pytest.approx(report["transfer_mohm"]["matrix"][0][1])
    assert shared["transfer_mohm"] > 0
    np.testing.assert_allclose(shared["current_shares"], [1, 1], atol=1e-8)
    spec = _request(board, optional=["H5"])
    op = unit_response(board, spec, "VDD", report["mesh_check"]["levels"][-1][0]["pitch_mm"])
    cap = Capacity(spec, [op])
    fractions = np.array([best["fractions"][ref] for ref in spec.loads])
    assert cap.rating(fractions)["i_max_a"] == pytest.approx(best["i_max_a"])
    for fraction in np.linspace(0, 1, 101):
        value = cap.rating(np.array([1 - fraction, fraction]))["i_max_a"]
        assert worst["i_max_a"] - 1e-8 <= value <= best["i_max_a"] + 1e-8


@pytest.mark.numerical
def test_unknown_port_question_only_if_verdict_can_flip():
    board = _coupon(branch=True)
    report = _solve(board, loads=["U1", "H5"], current=1.5)
    assert report["mesh_check"]["status"] == "converged"
    assert report["allocation"]["requested_split"]["decision"] == "within"
    assert report["decision"] == "allocation_sensitive"
    assert report["branches"][1]["external_headroom"]["other_loads"] == "fixed_total"
    question = report["question"]
    assert question["ref"] == "H5" and question["threshold_a"] == pytest.approx(_outer(0.15))
    assert question["text_zh"].count("？") == 1
    # The very same total fails when most current leaves the board.
    fixed = _solve(board, loads=["U1", "H5"], currents={"U1": 0.3, "H5": 1.2})
    assert fixed["question"] is None
    assert fixed["allocation"]["requested_split"]["decision"] == "exceeds"
    assert _solve(board, loads=["U1", "H5"], current=0.25)["question"] is None
    assert _solve(board, optional=["H5"], current=5)["question"] is None
    conflict = _solve(board, roles="conflict")
    assert conflict["status"] == "role_conflict" and conflict["branches"] == []
    assert conflict["question"]["kind"] == "connector_role"
    assert most_valuable_question([report, conflict]) == conflict["question"]


@pytest.mark.numerical
def test_optional_port_reserves_fixed_background_drop_without_diluting_load():
    board = _coupon(branch=True)
    report = _solve(board, optional=["H5"], current=0.5, budget=12)
    q = report["question"]
    z = np.array(report["transfer_mohm"]["matrix"])
    assert q["threshold_a"] == pytest.approx((12 - z[1, 0] * 0.5) / z[1, 1])
    assert q["threshold_a"] < report["branches"][1]["i_max_a"]
    assert report["branches"][1]["external_headroom"]["background_a"] == {"U1": 0.5}
    partial = _solve(board, loads=["U1", "H5"], currents={"U1": 0.1})
    assert partial["branches"][1]["external_headroom"]["background_a"] == {"U1": 0.1}
    assert "requested_split" not in partial["allocation"]


@pytest.mark.numerical
def test_uncertain_grid_suppresses_threshold_fix_and_decision():
    board = _coupon(branch=True)
    report = _solve(board, optional=["H5"], max_grid_cells=300, current=0.5)
    assert report["status"] == "mesh_unresolved" and not report["question"]
    assert report["mesh_check"]["reason"] == "resolution_cap"
    assert "allocation" not in report
    assert report["provisional_allocation"]["requested_split"]["decision"] == "mesh_unresolved"
    for row in report["branches"]:
        assert row["i_max_a"] is None and row["provisional_a"] > 0
        assert "fix_for_2x" not in row and "external_headroom" not in row
    stable = _solve(_coupon(), current=0.98)
    check = stable["mesh_check"]
    assert check["status"] == "converged" and len(check["levels"]) > 1
    assert stable["question"] is None


@pytest.mark.numerical
def test_options_are_finite_and_worker_contract_roundtrips():
    board = _coupon(branch=True)
    spec = _request(board, optional=["H5"], policy=EnvelopePolicy(30, 20, 150))
    assert EnvelopeSpec.from_dict(json.loads(json.dumps(asdict(spec)))) == spec
    for bad in (float("inf"), float("nan"), -1, 0, True):
        with pytest.raises(ValueError):
            EnvelopePolicy(max_trace_rise_c=bad)


@pytest.mark.numerical
@pytest.mark.parametrize("opt_out", [None, "DO_NOT_TRACK", "EPRJPHYS_TELEMETRY"])
def test_solver_tracks_only_anonymous_buckets_and_honors_opt_out(monkeypatch, opt_out):
    if opt_out:
        monkeypatch.setenv(opt_out, "1" if opt_out == "DO_NOT_TRACK" else "0")
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)
    board = _coupon(branch=True)
    board.name = "SecretCustomerBoard"
    _solve(board, optional=["H5"])
    events = get_telemetry_tracker().spool.read_recent_events()
    if opt_out:
        assert not events
        return
    assert len(events) == 1
    event = events[0]
    assert event["event"] == "solver.safe_current_envelope"
    assert event["properties"] == {"components_bucket": "1-10"}
    assert not any(k in json.dumps(event) for k in ("SecretCustomerBoard", "VDD", "J1", "H5", "U1"))


@pytest.mark.integration
@pytest.mark.watermark
def test_cli_zero_input_demo_includes_all_branches_one_question_and_verified_seal(
    capsys,
    tmp_path,
):
    board = str(demo_board_path())
    assert cli_main(["power", "scan", board]) == 0
    report = json.loads(capsys.readouterr().out)
    assert_seal_valid(report, expected_surface="cli")
    summary = report["safe_current_envelope"]
    assert report["scanned_count"] == len(find_power_rails())
    assert summary["branch_count"] == summary["rated_count"] >= 4
    ext_5v = find_header_connectors(net="+5V")[0].refdes
    assert summary["question"]["ref"] == ext_5v and summary["question"]["net"] == "+5V"
    assert json.dumps(report, ensure_ascii=False).count("？") == 1
    rails = {r["net"]: r["safe_current_envelope"] for r in report["rails"]}
    assert all(r["health_basis"] == "unit_current_trial" for r in report["rails"])
    assert all(r["operating_current_a"] is None for r in rails.values())
    assert rails["3V3"]["source_refs"] == ["LDO1"]
    headers_3v3 = {c.refdes for c in find_header_connectors(net="3V3")}
    assert {b["ref"] for b in rails["3V3"]["branches"] if b["i_max_a"] is not None} >= headers_3v3
    branches = {b["ref"]: b for b in rails["+5V"]["branches"]}
    assert branches["LDO1"]["limiter"] == "via"
    assert branches[ext_5v]["i_max_a"] == pytest.approx(1.17452, rel=5e-4)
    assert branches[ext_5v]["drop_mv_per_a"] == pytest.approx(42.5707, rel=5e-4)
    out = tmp_path / "power.json"
    # Auto mode may delegate to a running MCP daemon, which signs its own output.
    assert (
        cli_main(
            ["power", "solve", board, "--engine", "local", "--net", "+5V", "--out-json", str(out)]
        )
        == 0
    )
    file = json.loads(out.read_text(encoding="utf-8"))
    assert_seal_valid(file, expected_surface="cli")
    assert file["safe_current_envelope"]["question"] == summary["question"]
    assert file["safe_current_envelope"]["branches"] == rails["+5V"]["branches"]
    assert cli_main(["watermark", "extract", str(out), "--strict"]) == 0
    extracted = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert extracted["detail"]["mac_valid"] and extracted["payload"]["version"] == 1


@pytest.mark.integration
@pytest.mark.watermark
def test_mcp_envelope_survives_compaction_and_receives_overrides():
    client = McpSyncTestClient()
    args = {"board_path": str(demo_board_path()), "drop_pct": 3, "max_trace_rise_c": 30}
    full = client.call_dict("eprjphys_power_solve", dict(args, net="+5V", response_detail="full"))
    assert_seal_valid(full, expected_surface="mcp")
    limits = full["safe_current_envelope"]["limits"]
    assert limits["budget_mv"] == pytest.approx(150)
    assert limits["max_trace_rise_c"] == 30
    small_client = McpSyncTestClient(runtime=McpRuntimeContext(max_inline_chars=512))
    spilled = small_client.call_dict("eprjphys_power_scan", args, resolve_spill=False)
    assert spilled["truncated"] is True
    compact = small_client.read_resource_json(spilled["artifact_uri"])
    assert compact["safe_current_envelope"]["rated_count"] >= 4
    assert compact["safe_current_envelope"]["question"]["kind"] == "external_current"
    assert_seal_valid(compact, expected_surface="mcp")


@pytest.mark.numerical
def test_subpitch_throat_missed_by_both_half_and_quarter_grid_is_resampled():
    board = _coupon(plane=True)
    p = board.polygons[0]
    x0, x1 = 4.60, 4.65
    board.polygons[0] = replace(
        p, exterior_mm=tuple(({3: x0, 7: x1}.get(x, x), y) for x, y in p.exterior_mm)
    )
    report = _solve(board)
    assert report["mesh_check"]["levels"][0][0]["pitch_mm"] < x1 - x0
    row = report["branches"][0]
    assert x0 < row["bottleneck"]["x_mm"] < x1
    assert row["i_max_a"] == pytest.approx(_outer(0.15))
    capped = _solve(board, max_grid_cells=400)
    assert capped["status"] == "unrated" and capped["reason"] == "resolution_cap"
    assert not capped["question"]


@pytest.mark.numerical
def test_slot_does_not_merge_parallel_currents_and_diagonal_keeps_normal_width():
    board = _coupon()
    board.traces.clear()
    board.polygons.append(
        CopperPolygon(
            "VDD",
            "Top",
            ((-1, -0.4), (11, -0.4), (11, 0.4), (-1, 0.4), (-1, -0.4)),
            (((2, -0.1), (8, -0.1), (8, 0.1), (2, 0.1), (2, -0.1)),),
        )
    )
    op = unit_response(board, _request(board), "VDD", 0.5)
    ids = np.isclose(op.sections.x_mm, 5.0) & (op.sections.width_mm < 0.4)
    assert ids.sum() == 2
    np.testing.assert_allclose(op.sections.width_mm[ids], [0.3, 0.3])
    np.testing.assert_allclose(op.copper[ids, 0], [0.5, 0.5], atol=1e-9)
    board.polygons.clear()
    board.pads[-1] = replace(board.pads[-1], y_mm=10)
    board.traces = [TraceSegment("VDD", "Top", (0, 0), (10, 10), 0.15)]
    assert _solve(board)["branches"][0]["i_max_a"] == pytest.approx(_outer(0.15))


@pytest.mark.numerical
def test_internal_layer_fit_and_parallel_barrel_sharing():
    board = _coupon()
    board.stackup.insert(1, StackupLayer("Inner", 1, "copper", 35e-6))
    board.stackup[2:] = [replace(layer, index=layer.index + 1) for layer in board.stackup[2:]]
    board.traces = [replace(t, layer="Inner") for t in board.traces]
    board.pads = [replace(p, layer="Inner") for p in board.pads]
    row = _solve(board)["branches"][0]
    expected = (20 * (0.15 / 0.0254) ** 1.1 * (0.035 / 0.0254) ** 1.52 / 200) ** (1 / 1.9)
    assert row["i_max_a"] == pytest.approx(expected)
    assert row["bottleneck"]["layer"] == "Inner"
    parallel = _coupon(narrow=1.6, via=True)
    parallel.vias = [replace(parallel.vias[0], y_mm=y) for y in (-0.4, 0.4)]
    op = unit_response(parallel, _request(parallel), "VDD", 0.2)
    np.testing.assert_allclose(op.via[:, 0], [0.5, 0.5], atol=1e-8)
    pair = _solve(parallel, dx_mm=0.2)["branches"][0]
    assert pair["i_via_a"] == pytest.approx(2 * via_rated_current_a(0.15))


@pytest.mark.numerical
def test_known_ratio_port_requires_proportional_not_standalone_limit():
    board = _coupon(branch=True)
    report = _solve(board, loads=["U1", "H5"], weights={"U1": 9, "H5": 1})
    margin = report["branches"][1]["external_headroom"]
    assert margin["other_loads"] == "fixed_ratio"
    assert report["question"]["threshold_a"] == pytest.approx(
        report["allocation"]["requested_split"]["i_max_a"] / 10
    )
    assert report["question"]["threshold_a"] < report["branches"][1]["i_max_a"]


@pytest.mark.numerical
def test_signed_lp_matches_intersections_including_counterflow():
    # Exhaust every two-constraint vertex as an independent oracle.
    from itertools import combinations

    from eprjphys.solvers.envelope_limits import _maximize_total

    rng = np.random.default_rng(2026)
    for _ in range(12):
        matrix = np.vstack((np.eye(2) * 0.2, rng.normal(size=(6, 2))))
        rows = np.vstack((matrix, -matrix, -np.eye(2)))
        bounds = np.r_[np.ones(len(matrix) * 2), 0, 0]
        best = 0.0
        for pair in combinations(range(len(rows)), 2):
            basis = rows[list(pair)]
            if abs(np.linalg.det(basis)) < 1e-10:
                continue
            vertex = np.linalg.solve(basis, bounds[list(pair)])
            if np.all(rows @ vertex <= bounds + 1e-9):
                best = max(best, vertex.sum())
        answer = _maximize_total(matrix)
        assert np.all(answer >= 0) and np.all(np.abs(matrix @ answer) <= 1 + 1e-8)
        assert answer.sum() == pytest.approx(best, rel=1e-8)


@pytest.mark.numerical
def test_legacy_unconfirmed_sidecar_explores_ports_without_overriding_confirmed_roles():
    board = _coupon(branch=True)
    spec = _request(board, current=0.4)
    assert spec.primary == ("U1",) and spec.external == ("H5",)
    bill = solve_safe_current_envelope(board, spec)
    assert bill["allocation"]["requested_split"]["fractions"] == {"U1": 1.0}
    assert "U1 保持 0.4 A" in bill["question"]["text_zh"]
    rail = PowerRailIntent("VDD", source_refs=["J1"], load_refs=["U1"], confirmed=True)
    confirmed = envelope_spec(
        board,
        rail,
        replace(spec.plan, roles_confirmed=True),
        net="VDD",
        source_refs=["J1"],
        sink_refs=["U1"],
    )
    assert confirmed.loads == ("U1",) and not confirmed.external
    assert not solve_safe_current_envelope(board, confirmed)["question"]


@pytest.mark.numerical
def test_supply_budget_is_independent_of_copper_and_mesh():
    board = _coupon(branch=True)
    raw = _solve(board, current=0.6, optional=["H5"])
    assert raw["decision"] == "unknown"
    assert "优化分流" not in raw["summary_zh"]
    assert "请核对供电预算" in raw["summary_zh"]
    assert raw["allocation"]["best_case"]["scope"] == "copper_only_free_split"
    for roles in ("intent", "conflict"):
        report = _solve(board, current=0.6, optional=["H5"], supply_limit=0.5, roles=roles)
        assert report["decision"] == "exceeds"
        assert "超过供电预算 0.5 A" in report["summary_zh"]
    port = _solve(board, current=0.3, optional=["H5"], supply_limit=0.5)
    assert port["question"]["threshold_a"] == pytest.approx(0.2)


@pytest.mark.numerical
def test_device_limits_apply_to_fixed_and_unknown_splits():
    board = _coupon(branch=True)
    settings = dict(loads=["U1", "H5"], supply_limit=1.0, load_limits={"U1": 0.3, "H5": 0.2})
    fixed = _solve(board, currents={"U1": 0.4, "H5": 0.05}, **settings)
    assert fixed["decision"] == "exceeds"
    assert "U1 负载" in fixed["summary_zh"]
    assert _solve(board, current=0.6, **settings)["decision"] == "exceeds"
    assert _solve(board, current=0.4, **settings)["decision"] == "allocation_sensitive"
    assert _solve(board, current=0.1, **settings)["decision"] == "within"


@pytest.mark.numerical
def test_current_limits_roundtrip():
    from eprjphys.core.intent import power_intent_from_dict

    rail = PowerRailIntent("5V0", supply_limit_a=0.5, load_limits_a={"U2": 0.9})
    saved = power_intent_from_dict({"rails": [rail.to_compact_dict()]}).rails[0]
    assert saved.supply_limit_a == 0.5 and saved.load_limits_a == {"U2": 0.9}
    assert saved.max_current_a is None
    for bad in (False, 0, -1, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            PowerRailIntent("5V0", supply_limit_a=bad)


@pytest.mark.numerical
def test_power_summary_uses_only_the_operating_split():
    board = _coupon(branch=True)
    unknown = _solve(board)
    assert "供电预算和负载电流" in unknown["summary_zh"]
    assert "单独取电" not in unknown["summary_zh"] and "1 A" not in unknown["summary_zh"]
    assert unknown["power_budget"]["capacity_a"] is None
    draft = solve_safe_current_envelope(
        board, replace(_request(board, supply_limit=0.1), nominal_currents={"U1": 0.2})
    )
    assert draft["power_budget"]["estimated_onboard_a"] == 0.2
    assert draft["operating_current_a"] is None and draft["decision"] == "unknown"
    assert "板载负载估计 200 mA" in draft["summary_zh"]
    args = dict(loads=["U1", "H5"], supply_limit=0.2, load_limits={"U1": 0.3, "H5": 0.2})
    result = _solve(board, currents={"U1": 0.08, "H5": 0.02}, **args)
    assert result["power_budget"]["capacity_a"] == pytest.approx(0.2)
    assert result["power_budget"]["margin_a"] == pytest.approx(0.1)
    assert "受供电预算限制" in result["summary_zh"]
    args["load_limits"]["U1"] = 0.12
    device = _solve(board, currents={"U1": 0.08, "H5": 0.02}, **args)
    assert device["power_budget"]["capacity_a"] == pytest.approx(0.15)
    assert "U1 支路限值" in device["summary_zh"]
    assert _solve(board, current=0.1, **args)["power_budget"]["margin_a"] is None


def _six_layer_coupon(*, dense_holes: bool = False) -> BoardGeometry:
    board = BoardGeometry(
        "six_layer_coupon",
        stackup=[
            StackupLayer("L1", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 0.2e-3, material="FR4"),
            StackupLayer("L2", 2, "copper", 35e-6),
            StackupLayer("D2", 3, "dielectric", 0.2e-3, material="FR4"),
            StackupLayer("L3", 4, "copper", 35e-6),
            StackupLayer("D3", 5, "dielectric", 0.2e-3, material="FR4"),
            StackupLayer("L4", 6, "copper", 35e-6),
            StackupLayer("D4", 7, "dielectric", 0.2e-3, material="FR4"),
            StackupLayer("L5", 8, "copper", 35e-6),
            StackupLayer("D5", 9, "dielectric", 0.2e-3, material="FR4"),
            StackupLayer("L6", 10, "copper", 35e-6),
        ],
    )
    board.pads.extend(
        [
            Pad("J1", "1", "VDD", "L1", 0.0, 0.0, 1.0, 1.0),
            Pad("U1", "1", "VDD", "L1", 10.0, 0.0, 1.0, 1.0),
            Pad("J1", "2", "GND", "L6", 0.0, -3.0, 1.0, 1.0),
            Pad("U1", "2", "GND", "L6", 10.0, -3.0, 1.0, 1.0),
        ]
    )
    board.traces.extend(
        [
            TraceSegment("VDD", "L1", (0.0, 0.0), (5.0, 0.0), 1.0),
            TraceSegment("VDD", "L1", (5.0, 0.0), (10.0, 0.0), 0.2),
            TraceSegment("GND", "L6", (0.0, -3.0), (10.0, -3.0), 1.0),
        ]
    )
    if dense_holes:
        # 36 antipad holes + large perimeter/pitch ratio on a 6-layer board forces
        # the non-forced DC heuristic to pick use_cut_cells=False at coarse/fine pitch.
        holes = tuple(
            (
                (1.0 + 0.5 * c, 2.0 + 0.5 * r),
                (1.2 + 0.5 * c, 2.0 + 0.5 * r),
                (1.2 + 0.5 * c, 2.2 + 0.5 * r),
                (1.0 + 0.5 * c, 2.2 + 0.5 * r),
                (1.0 + 0.5 * c, 2.0 + 0.5 * r),
            )
            for r in range(6)
            for c in range(6)
        )
        board.polygons.append(
            CopperPolygon(
                "VDD",
                "L2",
                ((0.0, 1.5), (8.0, 1.5), (8.0, 6.0), (0.0, 6.0), (0.0, 1.5)),
                holes_mm=holes,
            )
        )
        # Push primitive count past 2048 so the 6-layer auto heuristic selects use_cut=False.
        board.traces.extend(
            TraceSegment("VDD", "L3", (0.0, 1.5 + 0.001 * i), (0.5, 1.5 + 0.001 * i), 0.1)
            for i in range(2050)
        )
    return board


@pytest.fixture(scope="module")
def demo_board():
    from eprjphys.adapters import load_board

    return load_board(demo_board_path())


@pytest.mark.integration
def test_cached_discretization_matches_uncached_on_demo_rails(demo_board):
    import yaml

    from eprjphys.core.intent import power_intent_from_dict
    from eprjphys.demo import demo_intent_text
    from eprjphys.solvers.operator_cache import CachedDiscretization

    board = demo_board
    intent = power_intent_from_dict(yaml.safe_load(demo_intent_text()))
    rails = {r.net: r for r in intent.rails}
    grid = CachedDiscretization(board, dx_mm=0.5, max_grid_cells=200_000)

    for net in tuple(rails):
        rail = rails[net]
        plan = resolve_precheck(
            rail,
            voltage_v=rail.nominal_voltage_v,
            current_a=rail.max_current_a,
            sink_currents=None,
            sink_weights=None,
            temp_c=25.0,
            source_refs=rail.source_refs,
            sink_refs=rail.load_refs,
        )
        spec = envelope_spec(
            board,
            rail,
            plan,
            net=net,
            source_refs=rail.source_refs,
            sink_refs=rail.load_refs,
        )
        uncached = solve_safe_current_envelope(board, spec)
        first = solve_safe_current_envelope(board, spec, discretization=grid)
        builds_after_first = grid.graph_builds
        hits_after_first = grid.graph_hits
        second = solve_safe_current_envelope(board, spec, discretization=grid)

        assert first == uncached
        assert second == uncached
        assert grid.graph_builds == builds_after_first
        expected_hits = len(first["mesh_check"]["levels"])
        assert grid.graph_hits == hits_after_first + expected_hits
        if net in ("+5V", "3V3"):
            assert expected_hits >= 2


@pytest.mark.numerical
def test_cached_discretization_six_layer_board_reuses_index_and_forces_cut_cells(monkeypatch):
    from eprjphys.solvers import operator_cache
    from eprjphys.solvers.operator_cache import CachedDiscretization

    board = _six_layer_coupon(dense_holes=True)
    spec = _request(board, current=0.25, dx_mm=0.5, max_grid_cells=200_000)
    grid = CachedDiscretization(board, dx_mm=0.5, max_grid_cells=200_000)

    seen_indices: list[object] = []
    orig_build = operator_cache.build_board_layer_specs

    def spy_build(*args, **kwargs):
        seen_indices.append(kwargs.get("_index"))
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(operator_cache, "build_board_layer_specs", spy_build)

    uncached = solve_safe_current_envelope(board, spec)
    first = solve_safe_current_envelope(board, spec, discretization=grid)
    builds_after_first = grid.graph_builds
    hits_after_first = grid.graph_hits
    calls_after_first = len(seen_indices)
    second = solve_safe_current_envelope(board, spec, discretization=grid)

    assert first == uncached
    assert second == uncached
    assert seen_indices and all(idx is grid._geometry_index() for idx in seen_indices)
    assert len(seen_indices) == calls_after_first
    assert grid.graph_builds == builds_after_first
    assert grid.graph_hits == hits_after_first + len(first["mesh_check"]["levels"])


@pytest.mark.numerical
def test_power_grid_cache_keys_isolate_pitch_cut_cells_and_budget():
    from eprjphys.solvers.operator_cache import CachedDiscretization

    board = _six_layer_coupon(dense_holes=True)
    grid = CachedDiscretization(board, dx_mm=0.5, max_grid_cells=200_000)

    # Non-forced DC on dense 6-layer board selects use_cut_cells=False.
    no_cut = grid.power_grid("VDD", False, dx_mm=0.5, max_grid_cells=200_000).copper("VDD")
    assert no_cut.dc_u is None
    assert grid.graph_builds == 1

    # Forced cut-cells must never return the cached non-cut-cell mesh.
    cut_05 = grid.power_grid(
        "VDD", False, dx_mm=0.5, max_grid_cells=200_000, force_cut_cells=True
    ).copper("VDD")
    assert cut_05 is not no_cut
    assert cut_05.dc_u is not None and cut_05.open_x_lo_mm is not None
    assert grid.graph_builds == 2

    # Different pitch gets its own cache entry.
    cut_025 = grid.power_grid(
        "VDD", False, dx_mm=0.25, max_grid_cells=200_000, force_cut_cells=True
    ).copper("VDD")
    assert cut_025 is not cut_05
    assert cut_025.dx_mm == pytest.approx(0.25)
    assert grid.graph_builds == 3

    # Different max_grid_cells gets its own cache entry.
    cut_budget = grid.power_grid(
        "VDD", False, dx_mm=0.5, max_grid_cells=100_000, force_cut_cells=True
    ).copper("VDD")
    assert cut_budget is not cut_05
    assert grid.graph_builds == 4

    # Different net gets its own cache entry.
    gnd_cut = grid.power_grid(
        "GND", False, dx_mm=0.5, max_grid_cells=200_000, force_cut_cells=True
    ).copper("GND")
    assert gnd_cut is not cut_05
    assert grid.graph_builds == 5

    # Thermal coupled mode on 6-layer board uses use_cut_cells=False and does not collide with dc.
    thermal_no_cut = grid.power_grid("VDD", True, dx_mm=0.5, max_grid_cells=200_000).copper("VDD")
    assert thermal_no_cut.dc_u is None and thermal_no_cut is not no_cut
    assert grid.graph_builds == 6

    # Re-requesting forced cut-cells hits the cache and still returns the cut-cell mesh.
    hits_before = grid.graph_hits
    again = grid.power_grid(
        "VDD", False, dx_mm=0.5, max_grid_cells=200_000, force_cut_cells=True
    ).copper("VDD")
    assert again is cut_05
    assert grid.graph_hits == hits_before + 1


@pytest.mark.numerical
def test_cached_discretization_rejects_mutated_or_distinct_board():
    from eprjphys.solvers.operator_cache import CachedDiscretization

    board = _coupon(branch=True)
    spec = _request(board, current=0.4, optional=["H5"])
    grid = CachedDiscretization(board, dx_mm=0.5, max_grid_cells=200_000)

    # Warm cache on original board.
    solve_safe_current_envelope(board, spec, discretization=grid)

    # Distinct board must raise board-mismatch error rather than serving stale meshes.
    other = _coupon(narrow=0.25, branch=True)
    with pytest.raises(ValueError, match="Board changed"):
        solve_safe_current_envelope(other, spec, discretization=grid)
    with pytest.raises(ValueError, match="Board changed"):
        unit_response(other, spec, "VDD", 0.5, discretization=grid)

    # Mutated board in-place must also raise board-mismatch error.
    board.traces.append(TraceSegment("VDD", "Top", (0, 0), (1, 0), 0.3))
    with pytest.raises(ValueError, match="Board changed"):
        solve_safe_current_envelope(board, spec, discretization=grid)
    with pytest.raises(ValueError, match="Board changed"):
        unit_response(board, spec, "VDD", 0.5, discretization=grid)
