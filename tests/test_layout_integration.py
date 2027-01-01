"""Regression through public entry points, including the embedded STM32 project."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters import load_board
from eprjphys.cli.main import main
from eprjphys.core.intent import load_power_intent
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.core.telemetry import (
    TELEMETRY_SPOOL_FILENAME,
    get_telemetry_tracker,
    reset_default_tracker,
)
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.pipeline import run_layout_audit
from eprjphys.server.http_bridge import CachedBoardEntry, _layout_input_hash, create_bridge_server
from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import WaiverEntry, default_manifest

DEMO = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
EXPECTED = {
    "LAY_DECOUPLING_LENGTH": 4,
    "LAY_POUR_NECK": 5,
    "LAY_CRYSTAL_NEXT_LAYER_VOID": 2,
    "LAY_CRYSTAL_THIN_POUR": 2,
    "LAY_CRYSTAL_VIA": 1,
    "EXTERNAL_HEADER_UNPROTECTED_POWER": 5,
    "EXTERNAL_PORT_MISSING_ESD_PROTECTION": 3,
    "LAY_ACUTE_ANGLE": 8,
    "LAY_COPPER_EDGE_CLEARANCE": 2,
    "LAY_TOMBSTONE_ASYMMETRY": 10,
}


@pytest.fixture(autouse=True)
def _local_only(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "client.key"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    for key in ("PROVIDER", "ENDPOINT", "KEY"):
        monkeypatch.delenv("EPRJPHYS_TELEMETRY_" + key, raising=False)
    reset_default_tracker()
    yield
    reset_default_tracker()


def _sealed(result):
    mark = verify_structured_dict(result)
    assert mark and mark.version == 1 and mark.mac_valid


def _sample():
    return BoardGeometry(
        "secret-project",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        components=[
            Component("U1", "U1", "Top", 0, 0, value="MCU", pin_functions={"1": "VDD", "2": "GND"})
        ],
        pads=[
            Pad("U1", "1", "secret-net", "Top", 0, 0, 0.4, 0.4),
            Pad("U1", "2", "GND", "Top", 1, 1, 0.4, 0.4),
        ],
    )


@pytest.mark.integration
def test_demo_readiness_cli_and_mcp_power_share_the_same_answer(tmp_path):
    before = hashlib.sha256(DEMO.read_bytes()).digest()
    output = tmp_path / "report.json"
    assert main(["board", "readiness", str(DEMO), "--limit", "50", "--out-json", str(output)]) == 0
    cli = json.loads(output.read_text(encoding="utf-8"))
    _sealed(cli)
    audit = cli["layout_audit"]
    assert audit["counts"] == EXPECTED and len(audit["decoupling_loops"]) == 5
    assert {r["pin"] for r in audit["findings"] if r["refdes"] == "U1"} == {
        item["pin"] for item in audit["decoupling_loops"] if item["length_mm"] > 10
    }
    u1 = {r["pin"]: r for r in audit["decoupling_loops"] if r["refdes"] == "U1"}
    assert set(u1) == {"9", "24", "36", "48"}
    # C18 looks only 3.27 mm away from this ground pin in XY. The actual
    # fill forces a detour around a void. Do not turn this into a ratline.
    assert u1["36"]["capacitor"] == "C18" and u1["36"]["ground_pin"] == "35"
    assert u1["36"]["capacitor_power_pin"] == "2"
    assert u1["36"]["capacitor_ground_pin"] == "1"
    assert u1["36"]["return_mm"] > 34 and u1["36"]["layer_changes"] >= 2
    client = McpSyncTestClient()
    for tool in ("eprjphys_board_readiness", "eprjphys_power_solve"):
        result = client.call_dict(tool, {"board_path": str(DEMO), "response_detail": "full"})
        assert result["ok"], result
        _sealed(result)
        assert result["layout_audit"]["counts"] == EXPECTED
        assert result["layout_audit"]["decoupling_loops"] == audit["decoupling_loops"]
    small_client = McpSyncTestClient(runtime=McpRuntimeContext(max_inline_chars=512))
    preview = small_client.call_dict(
        "eprjphys_board_readiness",
        {"board_path": str(DEMO)},
        resolve_spill=False,
    )
    assert preview["truncated"] is True and preview["artifact_uri"].startswith(
        "eprjphys://artifacts/"
    )
    full_preview = small_client.read_resource_json(preview["artifact_uri"])
    assert full_preview["layout_audit"]["counts"] == EXPECTED
    assert full_preview["ready"] == cli["ready"]
    loops = small_client.read_resource_json(
        preview["artifact_uri"] + "/slice/layout_audit/decoupling_loops"
    )
    assert loops["value"] == audit["decoupling_loops"]
    assert hashlib.sha256(DEMO.read_bytes()).digest() == before


@pytest.mark.integration
def test_audit_and_probes_share_exact_physical_endpoints_in_both_directions():
    import shapely as sh

    from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads

    board = load_board(DEMO)
    atlas = CopperAtlas(board, layout_pads(board))
    nets = {f"{p.refdes}.{p.pin}": p.net for p in board.pads}
    audit = run_layout_audit(
        load_board(DEMO), load_power_intent(DEMO.with_name("power-intent.yaml"))
    )
    for code, refs in {
        "EXTERNAL_HEADER_UNPROTECTED_POWER": {"H1", "H2", "H3", "H4", "H5"},
        "EXTERNAL_PORT_MISSING_ESD_PROTECTION": {"H1", "H5", "USB1"},
    }.items():
        assert {r["refdes"] for r in audit["findings"] if r["rule_code"] == code} == refs

    # Device-level footprints resolve these two headers in the current demo.
    assert {
        (p.refdes, p.net)
        for p in board.pads
        if p.refdes in {"H3", "H4"} and p.pin == "1" and not p.is_placeholder
    } == {("H3", "3V3"), ("H4", "3V3")}
    assert {
        (r["refdes"], r["pin"], r["net"])
        for r in audit["findings"]
        if r["rule_code"] == "EXTERNAL_HEADER_UNPROTECTED_POWER" and r["refdes"] in {"H3", "H4"}
    } == {("H3", "1", "3V3"), ("H4", "1", "3V3")}
    pairs, lengths = [], []
    for loop in audit["decoupling_loops"]:
        for cap, pin, length in (
            ("capacitor_power_pin", "pin", "power_mm"),
            ("capacitor_ground_pin", "ground_pin", "return_mm"),
        ):
            pairs.append(
                dict(
                    from_pad=f"{loop['capacitor']}.{loop[cap]}",
                    to_pad=f"{loop['refdes']}.{loop[pin]}",
                )
            )
            lengths.append(loop[length])
    assert len(pairs) == 10

    client = McpSyncTestClient()

    def routes(ports):
        reading = client.call_dict(
            "eprjphys_board_inspect",
            dict(board_path=str(DEMO), pairs=ports, include_routes=True, response_detail="full"),
        )
        rows = reading["baseline"]["pairs"]
        assert all(r["same_assigned_net"] for r in rows)
        return [r["copper_path"] for r in rows]

    # Reverse the batch as well as the terminals. A reversed cache entry in
    # the same graph would not exercise two independent searches.
    forward = routes(pairs)
    reverse = routes([dict(from_pad=r["to_pad"], to_pad=r["from_pad"]) for r in reversed(pairs)])
    for pair, a, b, mm in zip(pairs, forward, reversed(reverse), lengths, strict=True):
        assert a["status"] == b["status"] == "found"
        assert a["length_mm"] == b["length_mm"] == mm
        assert a["layer_changes"] == b["layer_changes"]
        assert a["points_mm"] == b["points_mm"][::-1]
        assert a["layers"] == b["layers"][::-1]
        net = nets[pair["from_pad"]]
        for i, p in enumerate(a["points_mm"][:-1]):
            q = a["points_mm"][i + 1]
            layer = a["layers"][i]
            if layer != a["layers"][i + 1]:
                assert p[:2] == pytest.approx(q[:2])
            elif p[:2] != q[:2]:
                segment = sh.LineString([p[:2], q[:2]])
                solid = atlas.solid(net, layer)
                assert solid.covers(segment) or solid.buffer(1e-7).covers(segment)


@pytest.mark.integration
def test_http_cached_slices_worker_and_assembly_cache_key(tmp_path):
    board = load_board(DEMO)
    intent = load_power_intent(DEMO.with_name("power-intent.yaml"))
    changed = replace(
        board,
        components=[replace(c, dnp=True) if c.refdes == "C19" else c for c in board.components],
    )
    assert _layout_input_hash(changed, intent) != _layout_input_hash(board, intent)
    turned = replace(
        board, components=[replace(c, angle_deg=c.angle_deg + 90) for c in board.components]
    )
    assert _layout_input_hash(turned, intent) != _layout_input_hash(board, intent)
    unresolved = replace(board, pads=[replace(board.pads[0], is_placeholder=True), *board.pads[1:]])
    assert _layout_input_hash(unresolved, intent) != _layout_input_hash(board, intent)
    server = create_bridge_server("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True)
    server.board_cache.put(CachedBoardEntry("demo", DEMO.name, board, intent))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def post(path, **params):
        req = Request(
            f"http://127.0.0.1:{server.server_port}/api/v1/{path}",
            data=json.dumps({"board_token": "demo", **params}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=90) as response:
            result = json.load(response)
        _sealed(result)
        assert result["layout_audit"]["counts"] == EXPECTED
        return result

    try:
        ready = post("board/readiness", config={"top_n": 1})
        assert ready["layout_audit"]["omitted"] == sum(EXPECTED.values()) - 1
        small = post("analyze", top_n=1, skip_return_path=True)
        assert small["layout_audit"]["omitted"] == sum(EXPECTED.values()) - 1
        full = post("analyze", top_n=50, skip_return_path=True)
        assert full["summary"]["cache_hit"]
        assert full["summary"]["layout_findings_count"] == sum(EXPECTED.values())
        assert not full["layout_audit"]["omitted"]
        worker = post("analyze", use_worker=True, top_n=50, skip_return_path=True)
        assert worker["summary"]["worker_isolated"]
        for response in (full, worker):
            manual = [r for r in response["findings"] if r["category"] == "layout"]
            assert len(manual) == sum(EXPECTED.values())
            assert (
                response["layout_audit"]["decoupling_loops"]
                == full["layout_audit"]["decoupling_loops"]
            )
            assert all(
                r["capacitor_power_pin"] == "2" and r["capacitor_ground_pin"] == "1"
                for r in response["layout_audit"]["decoupling_loops"]
            )
            assert all("zoom_box_mil" in r and not r["fix_patch_ids"] for r in manual)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_layout_gate_respects_waivers_and_incomplete_inputs(monkeypatch, tmp_path):
    board = _sample()
    monkeypatch.setattr(ci_runner, "load_board", lambda _: board)
    cfg = default_manifest(DEMO.name)
    cfg.gates.max_layout_findings = 0
    cfg.constraints.forbidden_keepout_overlap = False
    cfg.targets["pr-fast"].stages = ["constraints"]
    result = ci_runner.run_ci_pipeline(DEMO, manifest=cfg, out_dir=tmp_path)
    assert result["exit_code"] == 1, result
    assert {f["rule_id"] for f in result["findings"]} == {
        "LAY_DECOUPLING_MISSING",
        "GATE_MAX_LAYOUT_FINDINGS",
    }
    assert result["source_integrity_verified"]
    _sealed(json.loads((tmp_path / "ci-report.json").read_text(encoding="utf-8")))
    sarif = json.loads((tmp_path / "ci-report.sarif.json").read_text(encoding="utf-8"))
    _sealed(sarif)
    rows = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "LAY_DECOUPLING_MISSING"]
    assert len(rows) == 1 and "嘉立创 EDA" in rows[0]["message"]["text"]
    assert rows[0]["properties"]["limit"] == 1
    manifest = tmp_path / "eprjphys.yaml"
    manifest.write_text(json.dumps(cfg.to_dict()), encoding="utf-8")
    small_client = McpSyncTestClient(runtime=McpRuntimeContext(max_inline_chars=512))
    compact = small_client.call_dict(
        "eprjphys_ci_run",
        {"board_path": str(DEMO), "manifest_path": str(manifest)},
        resolve_spill=False,
    )
    assert compact["truncated"] is True
    resolved_verdict = small_client.read_resource_json(compact["artifact_uri"])
    assert not resolved_verdict["passed"]
    assert resolved_verdict["metrics"]["layout_gate_failed"]
    assert resolved_verdict["metrics"]["layout_unwaived_count"] == 1
    assert resolved_verdict["metrics"]["layout_limit"] == 0
    cfg.waivers.append(WaiverEntry("LAY_DECOUPLING_MISSING", "refdes:U1", "Reviewed", "test"))
    waived = ci_runner.run_ci_pipeline(DEMO, manifest=cfg)
    assert waived["exit_code"] == 0 and waived["metrics"]["layout_unwaived_count"] == 0
    board.pads[1] = replace(board.pads[1], net="DATA")
    board.components[0].pin_functions["2"] = "ID"
    partial = ci_runner.run_ci_pipeline(DEMO, manifest=cfg)
    assert partial["exit_code"] == 1 and partial["metrics"]["layout_skipped_count"] > 0
    assert any(f["rule_id"] == "GATE_MAX_LAYOUT_FINDINGS" for f in partial["findings"])


def test_layout_telemetry_is_bucketed_only(monkeypatch):
    monkeypatch.delenv("DO_NOT_TRACK")
    monkeypatch.delenv("EPRJPHYS_TELEMETRY", raising=False)
    tracker = get_telemetry_tracker()
    tracker.set_privacy(enabled=True)
    assert run_layout_audit(_sample())["finding_count"] == 1
    events = tracker.spool.read_pending_batch(max_events=100).events
    (event,) = [e for e in events if e["event"] == "solver.layout_audit"]
    assert event["status"] == "ok" and event["duration_ms"] >= 0
    assert set(event["properties"]) == {"components_bucket", "findings_bucket"}
    assert "secret" not in json.dumps(event).lower()


@pytest.mark.parametrize(("key", "value"), [("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")])
def test_layout_opt_out_writes_no_spool(monkeypatch, key, value):
    monkeypatch.delenv("DO_NOT_TRACK")
    monkeypatch.delenv("EPRJPHYS_TELEMETRY", raising=False)
    monkeypatch.setenv(key, value)
    tracker = get_telemetry_tracker()
    run_layout_audit(_sample())
    assert not (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).exists()
