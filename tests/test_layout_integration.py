"""Regression through public entry points, including the embedded STM32 project."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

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
from eprjphys.mcp.server import dispatch_tool
from eprjphys.pipeline import run_layout_audit
from eprjphys.server.http_bridge import CachedBoardEntry, _layout_input_hash, create_bridge_server
from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import WaiverEntry, default_manifest

DEMO = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
EXPECTED = {"LAY_DECOUPLING_LENGTH": 4, "LAY_POUR_NECK": 5}


@pytest.fixture(autouse=True)
def _local_only(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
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


def test_demo_readiness_cli_and_mcp_power_share_the_same_answer(tmp_path):
    before = hashlib.sha256(DEMO.read_bytes()).digest()
    output = tmp_path / "report.json"
    assert main(["board", "readiness", str(DEMO), "--out-json", str(output)]) == 0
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
    assert u1["36"]["return_mm"] > 34 and u1["36"]["layer_changes"] >= 2
    for tool in ("eprjphys_board_readiness", "eprjphys_power_solve"):
        result = dispatch_tool(tool, {"board_path": str(DEMO), "response_detail": "full"})
        assert result["ok"], result
        _sealed(result)
        assert result["layout_audit"]["counts"] == EXPECTED
        assert result["layout_audit"]["decoupling_loops"] == audit["decoupling_loops"]
    preview = dispatch_tool(
        "eprjphys_board_readiness", {"board_path": str(DEMO)}, compact_threshold_bytes=100
    )
    assert preview["truncated"] and preview["layout_audit"]["counts"] == EXPECTED
    assert preview["ready"] == cli["ready"]
    assert hashlib.sha256(DEMO.read_bytes()).digest() == before


def test_http_cached_slices_worker_and_assembly_cache_key(tmp_path):
    board = load_board(DEMO)
    intent = load_power_intent(DEMO.with_name("power-intent.yaml"))
    changed = replace(
        board,
        components=[replace(c, dnp=True) if c.refdes == "C19" else c for c in board.components],
    )
    assert _layout_input_hash(changed, intent) != _layout_input_hash(board, intent)
    server = create_bridge_server("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True)
    server.board_cache.put(CachedBoardEntry("demo", DEMO.name, board, intent))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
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
        assert ready["layout_audit"]["omitted"] == 8
        small = post("analyze", top_n=1, skip_return_path=True)
        assert small["layout_audit"]["omitted"] == 8
        full = post("analyze", top_n=30, skip_return_path=True)
        assert full["summary"]["cache_hit"]
        assert full["summary"]["layout_findings_count"] == 9
        assert not full["layout_audit"]["omitted"]
        worker = post("analyze", use_worker=True, top_n=30, skip_return_path=True)
        assert worker["summary"]["worker_isolated"]
        for response in (full, worker):
            manual = [r for r in response["findings"] if r["category"] == "layout"]
            assert len(manual) == 9
            assert all("zoom_box_mil" in r and not r["fix_patch_ids"] for r in manual)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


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
    compact = dispatch_tool(
        "eprjphys_gate_verdict",
        {"board_path": str(DEMO), "manifest_path": str(manifest)},
        compact_threshold_bytes=100,
    )
    assert compact["truncated"] and not compact["passed"]
    assert compact["metrics"]["layout_gate_failed"]
    assert compact["metrics"]["layout_unwaived_count"] == 1
    assert compact["metrics"]["layout_limit"] == 0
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
