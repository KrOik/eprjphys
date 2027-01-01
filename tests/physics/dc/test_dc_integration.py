"""DC precheck HTTP/fixture and DC port cache MCP/fixture integration tests."""

from __future__ import annotations

import base64
import importlib
import json
import os
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from _demo_board_helpers import find_header_connectors
from conftest import McpSyncTestClient, assert_seal_valid
from eprjphys.core.dc_precheck import resolve_precheck
from eprjphys.core.intent import PowerIntent, PowerRailIntent, load_power_intent
from eprjphys.core.ir import Pad
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.demo import demo_board_bytes, demo_board_path
from eprjphys.mcp import project_cache
from eprjphys.pipeline import (
    load_board_cached,
    load_or_draft_intent,
    run_board_analysis,
    run_draft_intent,
    save_intent,
)
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.pad_resistance import pad_resistance
from helpers.board_builders import PAIRS, TOP, pair, strip

pytestmark = pytest.mark.integration


# ===========================================================================
# Source: test_dc_precheck.py
# ===========================================================================


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def request(route, body=None):
        url = f"http://127.0.0.1:{server.server_port}/api/v1/{route}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=45) as response:
            return json.load(response)

    try:
        yield request
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        reset_default_tracker()


@pytest.fixture(scope="module")
def demo_board():
    return load_board_cached(demo_board_path())


@pytest.fixture(scope="module")
def demo_board_b64():
    return base64.b64encode(demo_board_bytes()).decode()


def raw_demo(bridge, content_base64: str | None = None):
    return bridge(
        "inspect",
        {
            "filename": "stm32-no-intent.epro2",
            "content_base64": (
                content_base64
                if content_base64 is not None
                else base64.b64encode(demo_board_bytes()).decode()
            ),
        },
    )


def test_schematic_draft_and_explicit_override(tmp_path):
    path = demo_board_path()
    draft_file = tmp_path / "draft.yaml"
    run_draft_intent(path, draft_file)
    rail = load_power_intent(draft_file).get_rail("3V3")
    assert rail.role_source in ("schematic", "pcb_topology")
    assert rail.source_refs == ["LDO1"] and rail.load_refs == ["U1"]
    expected_headers = sorted(c.refdes for c in find_header_connectors(net="3V3"))
    assert sorted(rail.optional_load_refs) == expected_headers
    assert rail.max_current_a is None and not rail.confirmed and not rail.has_drop_budget
    assert rail.voltage_inferred
    draft_file.write_text("rails: [{net: 3V3, max_ir_drop_mv: 50}]", encoding="utf-8")
    partial, _ = load_or_draft_intent(board_path=path, intent_path=draft_file)
    assert partial.get_rail("3V3").source_refs == ["LDO1"]
    save_intent(partial, draft_file)
    assert load_power_intent(draft_file).get_rail("3V3").has_drop_budget
    header_ref = expected_headers[-1]
    explicit = PowerRailIntent(
        net="3V3",
        source_refs=["LDO1"],
        load_refs=[header_ref],
        nominal_voltage_v=3.3,
        max_current_a=0.4,
        confirmed=True,
    )
    bundle = run_board_analysis(
        path, net="3V3", intent=PowerIntent(rails=[explicit]), skip_return_path=True
    )
    assert bundle.sink_refs == [header_ref]
    assert bundle.precheck["current_state"] == "confirmed"
    assert bundle.precheck["operating_current_a"] == pytest.approx(0.4)


@pytest.mark.integration
def test_raw_stm32_unit_response_and_budget_cache(bridge):
    inspected = raw_demo(bridge)
    rail = next(r for r in inspected["rails"] if r["net"] == "3V3")
    assert rail["role_source"] in ("schematic", "pcb_topology")
    assert rail["source_refs"] == ["LDO1"] and rail["load_refs"] == ["U1"]
    assert rail["max_current_a"] is None and rail["current_state"] == "unknown"
    params = dict(board_token=inspected["board_token"], net="3V3", skip_return_path=True)
    initial = bridge("analyze", params)
    p = initial["summary"]["precheck"]
    assert p["mode"] == "normalized" and not p["signoff"]
    assert p["operating_current_a"] is None and p["excitation_a"] == 1.0
    assert p["current_source"] == "unknown" and p["voltage_source"] == "net_name"
    assert p["budget_source"] == "default"
    # Cut-cell 2.5D DC baseline on the Apache-2.0 PCB-only demo board.
    assert p["max_drop_mv_per_a"] == pytest.approx(19.773036, rel=2e-4)
    assert p["ir_limit_a"] * p["max_drop_mv_per_a"] == pytest.approx(50)
    assert p["effective_resistance_mohm"] != p["max_drop_mv_per_a"]
    assert p["copper_loss_w_per_a2"] * 1000 == pytest.approx(p["effective_resistance_mohm"])
    cached = bridge("analyze", params)
    assert cached["cache"]["hit"] and cached["summary"]["precheck"] == p
    trial = bridge("analyze", dict(params, current_a=1.0))
    assert trial["summary"]["precheck"]["current_state"] == "trial"
    assert initial["cache"]["cache_key"] != trial["cache"]["cache_key"]
    assert initial["provenance"]["conditions_hash"] != trial["provenance"]["conditions_hash"]
    for budget in (8, 30):
        out = bridge("analyze", dict(params, max_ir_drop_mv=budget))
        q = out["summary"]["precheck"]
        assert q["budget_source"] == "request"
        assert q["ir_limit_a"] == pytest.approx(budget / p["max_drop_mv_per_a"])
        assert not out["cache"]["hit"]
    rules = bridge("analyze", dict(params, rule_overrides={"drop_warn_pct": 3}))
    assert rules["summary"]["precheck"]["budget_mv"] == pytest.approx(99)
    for bad in [0, -1, True, "nan", "inf"]:
        with pytest.raises(urllib.error.HTTPError) as e:
            bridge("analyze", dict(params, max_ir_drop_mv=bad))
        assert e.value.code == 400


def test_copper_purpose_survives_saved_split_and_separates_equal_user_loads():
    rail = PowerRailIntent(
        "3V3",
        max_current_a=0.5,
        confirmed=True,
        field_provenance={"max_current_a": {"purpose": "copper_stress", "value": 0.5}},
    )
    args = dict(
        voltage_v=3.3, sink_currents={"U1": 0.5}, sink_refs=["U1"], sink_weights=None, temp_c=35
    )
    saved = resolve_precheck(rail, current_a=None, **args)
    trial = resolve_precheck(rail, current_a=0.5, current_purpose="copper_stress", **args)
    actual = resolve_precheck(rail, current_a=0.5, **args)
    manual = resolve_precheck(rail, current_a=None, loads_override=True, **args)
    for plan in (saved, trial):
        assert plan.excitation_a == 0.5 and plan.operating_current_a is None
        assert plan.current_purpose == "copper_stress" and plan.current_state == "trial"
        assert plan.result(None, coupled=True)["trial_label_zh"] == "0.5 A 铜路压力试算"
    for plan in (actual, manual):
        assert plan.operating_current_a == 0.5 and plan.stress_current_a is None
        assert plan.result(None, coupled=True)["thermal_basis"] == "operating_current"
    unit = resolve_precheck(rail, current_a=None, mode="normalized", **args)
    assert unit.current_purpose == "unit_current_trial"
    assert unit.scaled_currents(args["sink_currents"]) == {"U1": 1.0}
    with pytest.raises(ValueError, match="current_purpose"):
        resolve_precheck(rail, current_a=None, current_purpose="copper_stress", **args)


@pytest.mark.integration
def test_builtin_sample_and_cold_reference(bridge):
    inspected = bridge("inspect", {"sample": "builtin"})
    params = dict(board_token=inspected["board_token"], net="3V3", skip_return_path=True)
    operating = bridge("analyze", dict(params, coupled=True))["summary"]
    assert operating["peak_temp_c"] is not None
    # The stress path ends at U1. Include spare headers in the screen without
    # treating this half-ampere test as normal MCU or LDO current.
    bill = operating["safe_current_envelope"]
    assert bill["allocation"]["requested_split"]["fractions"] == {"U1": 1.0}
    assert {b["ref"] for b in bill["branches"] if b["external"]} == {
        c.refdes for c in find_header_connectors(net="3V3")
    }
    p = operating["precheck"]
    assert p["mode"] == "operating"
    assert p["current_source"] == "copper_stress" and p["current_state"] == "trial"
    assert p["operating_current_a"] is None
    assert p["stress_current_a"] == pytest.approx(0.5)
    assert p["thermal_basis"] == "copper_stress"
    assert operating["health_basis"] == "copper_stress"
    assert "铜路压力试算" in operating["overall_summary"]
    toolbar = bridge("analyze", dict(params, current_a=0.5, current_purpose="copper_stress"))
    actual = bridge("analyze", dict(params, current_a=0.5))
    assert toolbar["summary"]["health_basis"] == "copper_stress"
    assert actual["summary"]["health_basis"] == "operating"
    assert toolbar["cache"]["cache_key"] != actual["cache"]["cache_key"]
    assert toolbar["summary"]["max_drop_mv"] == actual["summary"]["max_drop_mv"]
    normalized = bridge("analyze", dict(params, analysis_mode="normalized"))["summary"]
    uncoupled = bridge("analyze", params)["summary"]
    assert uncoupled["current_a"] == 0.5
    unit_thermal = bridge("analyze", dict(params, analysis_mode="normalized", coupled=True))[
        "summary"
    ]
    # Shared thermal maps cover the whole board. Standalone DC crops to the net.
    # Match the physical lattice when testing 1 A vs 0.5 A cold linearity.
    for unit, trial in ((normalized, uncoupled), (unit_thermal, operating)):
        u, t = unit["precheck"], trial["precheck"]
        assert u["excitation_a"] == 1.0 and t["excitation_a"] == pytest.approx(0.5)
        for key in ("dx_mm", "dy_mm", "grid_lower_mm", "active_cells"):
            assert u[key] == t[key]
        assert u["max_drop_mv_per_a"] == pytest.approx(t["max_drop_mv_per_a"], rel=1e-6)
    assert unit_thermal["precheck"]["thermal_basis"] == "unit_current_trial"
    assert normalized["precheck"]["grid_lower_mm"] != p["grid_lower_mm"]
    assert normalized["precheck"]["active_cells"] != p["active_cells"]


def test_cold_reference_can_be_reproduced_across_crops_on_a_shared_grid(demo_board):
    import math

    from eprjphys.core.dc_precheck import dc_reference
    from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board

    board = demo_board
    dx = 0.5

    def solve(amps, bounds):
        return dc_reference(
            solve_dc_ir_from_board(
                board,
                "3V3",
                source_refs=["LDO1"],
                sink_refs=["U1"],
                dx_mm=dx,
                dy_mm=dx,
                temp_c=25,
                total_current_a=amps,
                bounds_mm=bounds,
                ignore_disconnected_sinks=True,
            )
        )

    cropped = solve(1, None)
    full = board.bounding_box_mm()
    unaligned = solve(0.5, full)
    # Enlarge to cover the full board and retain the crop's sampling positions.
    aligned = tuple(
        x + math.floor((low - x) / dx) * dx
        for x, low in zip(cropped["grid_lower_mm"], full[:2], strict=True)
    ) + tuple(full[2:])
    grown = solve(0.5, aligned)
    assert cropped["active_cells"] == grown["active_cells"] != unaligned["active_cells"]
    assert cropped["grid_lower_mm"] != grown["grid_lower_mm"]
    assert cropped["max_drop_mv_per_a"] == pytest.approx(grown["max_drop_mv_per_a"], rel=1e-6)
    assert cropped["max_drop_mv_per_a"] != pytest.approx(unaligned["max_drop_mv_per_a"], rel=1e-6)


@pytest.mark.integration
def test_intent_save_does_not_bulk_confirm(bridge, tmp_path):
    token = raw_demo(bridge)["board_token"]
    payload = bridge(f"intent?board_token={token}&net=3V3")["intent"]
    rail = next(r for r in payload["rails"] if r["net"] == "3V3")
    rail.update(max_current_a=0.5, max_ir_drop_mv=8)
    for item in payload["rails"]:
        item["confirmed"] = True
    payload["devices"] = [{"refdes": "U1", "confirmed": True, "dissipation_w": 0.1}]
    path = tmp_path / "power-intent.yaml"
    body = dict(board_token=token, repo_root=str(tmp_path), intent=payload, intent_path=str(path), save_to_disk=True)
    bridge("intent", body)
    saved = load_power_intent(path)
    assert not any(r.confirmed for r in saved.rails + saved.devices)
    assert saved.get_rail("+5V").max_current_a is None
    bridge("intent", dict(body, net="3V3"))
    saved = load_power_intent(path)
    assert [r.net for r in saved.rails if r.confirmed] == ["3V3"]
    assert not saved.devices[0].confirmed
    bridge(f"intent?board_token={token}&net=3V3")
    params = dict(board_token=token, net="3V3", skip_return_path=True, use_cache=True)
    p = bridge("analyze", params)["summary"]["precheck"]
    assert p["current_state"] == "confirmed"
    assert p["budget_source"] == "intent" and p["budget_mv"] == 8
    rail["max_current_a"] = 0.25
    bridge("intent", body)
    q = bridge("analyze", params)["summary"]["precheck"]
    assert q["current_state"] == "trial" and q["operating_current_a"] == 0.25


@pytest.mark.integration
def test_supply_budget_changes_final_verdict_without_clamping_load(bridge):
    token = raw_demo(bridge)["board_token"]
    payload = bridge(f"intent?board_token={token}&net=3V3")["intent"]
    rail = next(r for r in payload["rails"] if r["net"] == "3V3")
    params = dict(board_token=token, net="3V3", skip_return_path=True, current_a=0.6)
    for budget in (0.5, 0.8):
        rail.update(supply_limit_a=budget, load_limits_a={"U1": 0.9})
        bridge("intent", dict(board_token=token, intent=payload, net="3V3", save_to_disk=False))
        for worker in (False, True):
            summary = bridge("analyze", dict(params, use_worker=worker))["summary"]
            assert summary["precheck"]["operating_current_a"] == 0.6
            env = summary["safe_current_envelope"]
            assert env["supply_limit_a"] == budget
            assert env["decision"] == ("exceeds" if budget < 0.6 else "within")
            if budget < 0.6:
                assert summary["health_level"] == "error"
                assert "超过供电预算" in summary["overall_summary"]


@pytest.mark.integration
def test_fixed_load_shares_and_worker(bridge):
    params = dict(
        board_token=raw_demo(bridge)["board_token"],
        net="3V3",
        skip_return_path=True,
        sink_refs=["U1", (header_ref := find_header_connectors(net="3V3")[0].refdes)],
        sink_currents={"U1": 0.1, header_ref: 0.4},
        max_ir_drop_mv=8,
    )
    trial = bridge("analyze", params)["summary"]
    assert trial["current_a"] == 0.5
    assert trial["precheck"]["current_source"] == "sink_currents"
    normalized = bridge("analyze", dict(params, analysis_mode="normalized"))["summary"]
    assert normalized["precheck"]["ir_limit_a"] == pytest.approx(trial["precheck"]["ir_limit_a"])
    assert normalized["max_drop_mv"] == pytest.approx(2 * trial["max_drop_mv"], abs=0.003)
    worker = bridge("analyze", dict(params, use_worker=True))["summary"]["precheck"]
    assert worker["ir_limit_a"] == pytest.approx(trial["precheck"]["ir_limit_a"], rel=1e-5)


def test_incomplete_loads_withhold_limit(demo_board):
    import copy

    from eprjphys.core.ir import Pad
    from eprjphys.pipeline import bundle_to_compact_dict

    board = copy.deepcopy(demo_board)
    board.pads.append(Pad("TP_OPEN", "1", "3V3", "Top Layer", 0.5, 0.5, 0.6, 0.6))
    bundle = run_board_analysis(
        board,
        net="3V3",
        source_refs=["LDO1"],
        sink_refs=["U1", "TP_OPEN"],
        skip_return_path=True,
    )
    result = bundle_to_compact_dict(bundle)
    assert result["skipped_sinks"] == ["TP_OPEN.1"]
    assert result["precheck"]["status"] == "incomplete_loads"
    assert "ir_limit_a" not in result["precheck"]


def test_pcb_only_and_device_only_intent(demo_board):
    board = demo_board
    intent = PowerIntent(ambient_temp_c=40.0)
    b = run_board_analysis(board, net="3V3", intent=intent, coupled=True, skip_return_path=True)
    assert not intent.rails
    assert b.source_refs == ["LDO1"] and b.sink_refs == ["U1"]
    assert b.precheck["role_source"] == "pcb_topology"
    assert b.precheck["current_state"] == "unknown"
    assert b.precheck["thermal_basis"] == "unit_current_trial"
    assert b.precheck["copper_temp_c"] == 40
    assert b.coupled_result is not None
    assert b.precheck["max_drop_mv_per_a"] > 10.05664


def test_default_voltage_does_not_create_a_percentage_budget():
    rail = PowerRailIntent("VDD", role_source="conflict")
    args = dict(
        voltage_v=3.3,
        current_a=None,
        sink_currents=None,
        sink_weights=None,
        temp_c=25,
        warn_pct=3,
        sink_override=True,
    )
    plan = resolve_precheck(rail, **args)
    assert plan.voltage_state == "default"
    assert plan.budget_source == "default" and plan.budget_mv == 50
    response = dict(status="ok", max_drop_mv_per_a=10, total_current_a=1)
    blocked = plan.result(response)
    assert blocked["status"] == "role_conflict" and "ir_limit_a" not in blocked
    trial = resolve_precheck(rail, voltage_override=True, source_override=True, **args)
    assert trial.voltage_state == "trial"
    assert trial.result(response)["ir_limit_a"] == pytest.approx(9.9)
    for invalid in (
        dict(max_drop_mv_per_a=0),
        dict(total_current_a=0.5),
        dict(status="balance_failed"),
    ):
        assert "ir_limit_a" not in trial.result({**response, **invalid})


def test_explicit_load_map_with_builtin_intent_and_budget():
    path = demo_board_path()
    intent_path = path.with_name("power-intent.yaml")
    options = dict(net="3V3", intent_path=intent_path, skip_return_path=True, max_ir_drop_mv=5)
    b = run_board_analysis(path, sink_currents={"U1": 0.25}, **options)
    assert b.precheck["current_source"] == "sink_currents"
    assert b.precheck["operating_current_a"] == pytest.approx(0.25)
    limit = b.precheck["ir_limit_a"]
    at_limit = run_board_analysis(path, current_a=limit, **options)
    assert at_limit.ir_result.max_ir_drop_v * 1000 == pytest.approx(5, rel=1e-6)
    assert at_limit.precheck["max_drop_mv_per_a"] == pytest.approx(b.precheck["max_drop_mv_per_a"])
    with pytest.raises(ValueError, match="current_a"):
        run_board_analysis(path, current_a=0.3, analysis_mode="normalized", **options)


def test_stale_roles_and_partial_load_map_do_not_create_limits():
    header_ref = find_header_connectors(net="3V3")[0].refdes
    rail = PowerRailIntent("3V3", source_refs=["LDO1"], load_refs=["U1", header_ref])
    options = dict(net="3V3", intent=PowerIntent(rails=[rail]), skip_return_path=True)
    path = demo_board_path()
    partial = run_board_analysis(path, sink_currents={"U1": 0.1}, **options)
    assert partial.precheck["status"] == "incomplete_loads"
    assert "ir_limit_a" not in partial.precheck
    complete = run_board_analysis(path, current_a=0.5, sink_currents={"U1": 0.1}, **options)
    assert complete.precheck["status"] == "ok"
    rail.load_refs = ["U1", "U_missing"]
    rail.confirmed = True
    stale = run_board_analysis(path, **options)
    assert stale.precheck["status"] == "role_conflict" and not stale.precheck["roles_confirmed"]
    assert "ir_limit_a" not in stale.precheck


@pytest.mark.integration
@pytest.mark.watermark
def test_envelope_scan_analyze_worker_and_cache(bridge):
    token = raw_demo(bridge)["board_token"]
    scan = bridge("scan-rails", {"board_token": token})
    assert_seal_valid(scan, expected_surface="ext_ui")
    assert scan["safe_current_envelope"]["rated_count"] == scan["safe_current_envelope"]["branch_count"]
    assert scan["safe_current_envelope"]["rated_count"] >= 4
    ext_5v = find_header_connectors(net="+5V")[0].refdes
    assert scan["safe_current_envelope"]["question"]["ref"] == ext_5v
    params = dict(board_token=token, net="+5V", skip_return_path=True)
    base = bridge("analyze", params)
    assert_seal_valid(base, expected_surface="ext_ui")
    env = base["summary"]["safe_current_envelope"]
    assert env["question"] == scan["safe_current_envelope"]["question"]
    assert base["summary"]["health_basis"] == "unit_current_trial"
    assert base["summary"]["overall_summary"] == (
        base["summary"]["precheck"]["trial_label_zh"] + "。" + env["summary_zh"]
    )
    trial = bridge("analyze", dict(params, max_trace_rise_c=5, drop_pct=3))
    assert trial["cache"]["cache_key"] != base["cache"]["cache_key"]
    assert trial["provenance"]["conditions_hash"] != base["provenance"]["conditions_hash"]
    thermal = trial["summary"]["safe_current_envelope"]
    assert thermal["limits"]["max_trace_rise_c"] == 5
    assert thermal["limits"]["budget_mv"] == pytest.approx(150)
    assert thermal["branches"][0]["i_max_a"] < env["branches"][0]["i_max_a"]
    cached = bridge("analyze", dict(params, max_trace_rise_c=5, drop_pct=3))
    assert cached["cache"]["hit"] and cached["summary"]["safe_current_envelope"] == thermal
    worker = bridge("analyze", dict(params, max_trace_rise_c=5, drop_pct=3, use_worker=True))
    assert_seal_valid(worker, expected_surface="ext_ui")
    isolated = worker["summary"]["safe_current_envelope"]
    assert isolated["limits"] == thermal["limits"]
    assert isolated["question"]["ref"] == thermal["question"]["ref"]
    for a, b in zip(isolated["branches"], thermal["branches"], strict=True):
        assert a["ref"] == b["ref"] and a["limiter"] == b["limiter"]
        assert a["i_max_a"] == pytest.approx(b["i_max_a"], rel=1e-6)
    for bad in (
        {"max_trace_rise_c": 0},
        {"max_via_rise_c": True},
        {"drop_pct": 101},
        {"max_density_a_mm2": "nan"},
    ):
        with pytest.raises(urllib.error.HTTPError) as error:
            bridge("analyze", dict(params, **bad))
        assert error.value.code == 400


def test_calibrated_draft_provenance_distinguished_from_explicit_intent():
    derived_drop = PowerRailIntent(
        "3V3",
        max_ir_drop_mv=82.5,
        field_provenance={
            "max_ir_drop_mv": {
                "value": 82.5,
                "source": "power_tree_derived",
                "confidence": "low",
                "basis": "Voltage-class 2.5% of 3.3 V",
            },
            "supply_limit_a": {
                "value": 0.5,
                "source": "datasheet_catalog",
                "confidence": "high",
                "basis": "ME6211 Iout_max=0.5 A",
            },
        },
        supply_limit_a=0.5,
    )
    assert not derived_drop.has_drop_budget
    assert derived_drop.declared_supply_limit_a is None

    # User editing the value away from the auto-draft provenance marks it active.
    derived_drop.max_ir_drop_mv = 30.0
    derived_drop.supply_limit_a = 0.8
    assert derived_drop.has_drop_budget
    assert derived_drop.declared_supply_limit_a == pytest.approx(0.8)

    # Confirming an auto-drafted rail promotes its supply limit; datasheet drop budget is active.
    datasheet_rail = PowerRailIntent(
        "3V3",
        max_ir_drop_mv=82.5,
        supply_limit_a=0.5,
        confirmed=True,
        field_provenance={
            "max_ir_drop_mv": {
                "value": 82.5,
                "source": "datasheet_catalog",
                "confidence": "high",
                "basis": "50% DC IR share of Vtol",
            },
            "supply_limit_a": {
                "value": 0.5,
                "source": "datasheet_catalog",
                "confidence": "high",
                "basis": "ME6211",
            },
        },
    )
    assert datasheet_rail.has_drop_budget
    assert datasheet_rail.declared_supply_limit_a == pytest.approx(0.5)

    # Explicit user-supplied limits without auto-draft provenance remain active unconfirmed.
    manual = PowerRailIntent("5V", max_ir_drop_mv=50.0, budget_explicit=True, supply_limit_a=1.2)
    assert manual.has_drop_budget
    assert manual.declared_supply_limit_a == pytest.approx(1.2)


# ===========================================================================
# Source: test_dc_port_cache.py
# ===========================================================================


def _write_mini_eprj3(board_dir: Path) -> Path:
    """Create a tiny connected 2-layer .eprj3 fixture for DC port cache tests."""
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_pad.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")

    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_int","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"mcp_cli_int_board"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":60}|',
        '{"type":"LINE","ticket":71,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        '"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,600,0,600,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,600,650,600,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _call_probe(client: McpSyncTestClient, tool: str, **kwargs):
    data = client.call_dict("eprjphys_" + tool, kwargs)
    assert data.get("ok") is True, data
    return data


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    project_cache.clear_projects()
    yield
    project_cache.clear_projects()
    reset_default_tracker()


@pytest.fixture
def counts(monkeypatch):
    module = importlib.import_module("eprjphys.solvers.pad_resistance")
    calls = dict.fromkeys(("BoardGeometryIndex", "_mesh_for_pitch", "_solve"), 0)

    def wrap(name, original):
        def counted(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        return counted

    for name in calls:
        monkeypatch.setattr(module, name, wrap(name, getattr(module, name)))
    return calls


def _port(data):
    return data["baseline"]["results"][0]


def test_new_pitch_reuses_coarse_port_and_fine_readings_are_independent(tmp_path, counts):
    client = McpSyncTestClient(profile="pcb-probes")
    path = _write_mini_eprj3(tmp_path / "test.eprj3")
    loader = dict(board_path=str(path), response_detail="full")
    p = dict(from_pad="J1.1", to_pad="U1.1")

    def run(pairs, **opts):
        return _call_probe(client, "power_resistance", **loader, pairs=pairs, **opts)

    row = _port(run([p], dx_mm=0.3))
    assert row["status"] == "solved"
    row["balance"]["passed"] = False
    row["sinks"].clear()
    both = _port(run([p], dx_mm=0.3, check_dx_mm=0.2))
    assert list(counts.values()) == [2, 2, 2] and both["balance"]["passed"]
    assert both["sinks"] and both["mesh_check"]["status"] == "solved"
    fine = _port(run([p], dx_mm=0.2))
    assert list(counts.values()) == [2, 2, 2]
    assert fine["resistance_mohm"] == both["mesh_check"]["resistance_mohm"]
    assert not fine.keys() & {"change_mohm", "change_pct", "mesh_check"}
    explicit = _port(run([p], dx_mm=0.3, current_a=0.01, temp_c=25, grid_origin_mm=[0, 0]))
    assert explicit == {k: v for k, v in both.items() if k != "mesh_check"}
    reverse = dict(from_pad=p["to_pad"], to_pad=p["from_pad"])
    result = run([reverse, p], dx_mm=0.3)["baseline"]["results"]
    assert list(counts.values()) == [3, 3, 3]
    assert result[0]["sources"] == ["U1.1"] and result[1] == explicit
    assert run([p, reverse], dx_mm=0.3)["baseline"]["results"] == result[::-1]
    assert list(counts.values()) == [3, 3, 3]
    diagnostic = project_cache.cache_info()
    assert diagnostic["dc_port_hits"] == 6 and diagnostic["dc_port_misses"] == 3
    assert "J1.1" not in json.dumps(diagnostic)


def test_center_contacts_round_trip_through_the_serialized_port_cache(tmp_path, counts):
    client = McpSyncTestClient(profile="pcb-probes")
    board = _write_mini_eprj3(tmp_path / "contacts.eprj3")

    def read(**opts):
        data = _call_probe(
            client,
            "power_resistance",
            board_path=str(board),
            pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
            response_detail="full",
            dx_mm=0.1,
            **opts,
        )
        assert data["conditions"].get("port_radius_mm") == opts.get("port_radius_mm")
        return _port(data)

    full = read()
    small = read(port_radius_mm=0.05)
    large = read(port_radius_mm=0.10)
    assert "contact_calibration" not in full
    assert small["contact_calibration"]["port_contacts"] == 2
    assert small["resistance_mohm"] > large["resistance_mohm"] > full["resistance_mohm"]
    # Explicit default current bypasses query reuse but binds the same DC port.
    assert read(port_radius_mm=0.05, current_a=0.01) == small
    assert read(current_a=0.01) == full
    assert counts["_solve"] == 3
    assert project_cache.cache_info()["dc_port_hits"] == 2


def test_currents_temp_origin_grid_limit_and_different_file_never_alias(tmp_path, counts):
    client = McpSyncTestClient(profile="pcb-probes")
    source = _write_mini_eprj3(tmp_path / "a.eprj3")
    total = project_cache.cache_info()
    assert total["dc_port_hits"] == total["dc_port_misses"] == 0

    def read(**opts):
        return _port(
            _call_probe(
                client,
                "power_resistance",
                board_path=str(source),
                pairs=[pair("J1.1", "U1.1")],
                response_detail="full",
                dx_mm=0.3,
                **opts,
            )
        )

    before = read()
    assert read(current_a=0.03)["requested_current_a"] == 0.03
    assert read(temp_c=50)["resistance_mohm"] > before["resistance_mohm"]
    assert read(grid_origin_mm=[0.1, 0.2])["grid_lower_mm"] != before["grid_lower_mm"]
    assert read(max_grid_cells=1)["status"] == "unresolved"
    assert counts["_solve"] == 5 and project_cache.cache_info()["dc_port_hits"] == 0
    pcb = source / "PCB" / "board.epcb2"
    saved = pcb.stat()
    pcb.write_bytes(pcb.read_bytes().replace(b'"width":60', b'"width":20'))
    os.utime(pcb, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert read()["resistance_mohm"] > before["resistance_mohm"]
    assert counts["_solve"] == 6 and project_cache.cache_info()["dc_port_hits"] == 0


def test_simultaneous_excitations_do_not_reuse_independent_drop_or_other_board(counts):
    board = strip()
    board.pads.append(Pad("U1", "9", "PWR", TOP, 5, 1, 1, 2))
    snapshot = project_cache.Project(Path("memory"), b"demo")
    reuse = snapshot.measure_dc_port
    sinks = [dict(pad="U1.8", current_a=0.02), dict(pad="U1.9", current_a=0.01)]

    def multi(values):
        return _port(
            pad_resistance(board, sources=["J1.1"], sinks=values, dx_mm=0.2, _reuse_port=reuse)
        )

    ref = multi(sinks)
    assert multi(sinks) == ref and counts["_solve"] == 1
    assert multi(sinks[::-1])["sinks"] == sinks[::-1] and counts["_solve"] == 2
    changed = [sinks[0], dict(sinks[1], current_a=0.03)]
    assert multi(changed)["sink_drops_mv"] != ref["sink_drops_mv"]
    assert counts["_solve"] == 3
    row = _port(pad_resistance(board, pairs=PAIRS, current_a=0.02, dx_mm=0.2, _reuse_port=reuse))
    assert row["sink_drops_mv"]["U1.8"] < ref["sink_drops_mv"]["U1.8"]
    assert counts["_solve"] == 4
    broken = strip()
    broken.polygons.clear()
    report = pad_resistance(
        board, after=broken, pairs=PAIRS, current_a=0.02, dx_mm=0.2, _reuse_port=reuse
    )
    assert report["after"]["results"][0]["status"] == "unresolved" and report["delta"] == [None]
    assert counts["_solve"] == 5


def test_port_lru_is_bounded_and_only_caches_solved_values(monkeypatch):
    monkeypatch.setattr(project_cache, "_MAX_DC_PORTS", 2)
    snap = project_cache.Project(Path("memory"), b"snapshot")
    misses = []

    def get(k, status="solved"):
        def solve():
            misses.append(k)
            return dict(status=status, reading=k)

        return snap.measure_dc_port((k,), solve)

    for i in (1, 2, 1, 3, 2):
        get(i)
    assert misses == [1, 2, 3, 2] and project_cache.cache_info()["dc_port_evictions"] == 2
    get(4, "unresolved")
    assert get(4)["status"] == "solved" and misses[-2:] == [4, 4]
    monkeypatch.setattr(project_cache, "_MAX_SAVED_BYTES", 128)
    snap.measure("other", {}, lambda: dict(baseline="X" * 100))
    assert snap._saved_bytes + snap._port_bytes <= 128
    assert not snap._dc_ports
    project_cache.clear_projects()
    assert project_cache.cache_info()["dc_port_hits"] == 0


def test_concurrent_reader_reorders_two_excitations_without_solving_again(tmp_path, counts):
    client = McpSyncTestClient(profile="pcb-probes")
    path = _write_mini_eprj3(tmp_path / "c.eprj3")
    first = pair("J1.1", "U1.1")
    other = pair("U1.1", "J1.1")

    def run(i):
        order = [first, other] if i % 2 else [other, first]
        response = _call_probe(
            client,
            "power_resistance",
            board_path=str(path),
            pairs=order,
            dx_mm=0.3,
            temp_c=25.0,
            response_detail="full",
        )
        assert [v["sources"][0] for v in response["baseline"]["results"]] == [
            v["from_pad"] for v in order
        ]

    # Warm only the directory. No port readings should exist at this point.
    _call_probe(client, "board_inspect", board_path=str(path), view="pads")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run, range(16)))
    assert list(counts.values()) == [1, 1, 2]
    assert project_cache.cache_info()["dc_port_hits"] == 2
