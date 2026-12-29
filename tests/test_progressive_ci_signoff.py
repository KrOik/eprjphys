"""End-to-end incremental signoff contracts, including browserless UI checks."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import WaiverEntry, default_manifest

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "tests/fixtures/public/mini_2layer.epro2"


def test_progress_has_frozen_graded_stages_and_live_physics(monkeypatch: pytest.MonkeyPatch):
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.max_ir_drop_mv = 15
    manifest.gates.max_temp_rise_c = 2
    manifest.gates.max_impedance_violations = 0
    manifest.gates.fail_on_expired_waivers = False
    manifest.waivers = [
        WaiverEntry("GATE_MAX_TEMP_RISE_C", reason="Fixture", approved_by="test"),
        WaiverEntry("OLD_RULE", reason="Old", approved_by="test", expires_on="2020-01-01"),
    ]
    frames: list[dict[str, Any]] = []

    def rails(*args, **kwargs):
        assert "电源轨" in frames[-1]["current_detail_zh"]
        rail = SimpleNamespace(net="VCC", max_drop_mv=25.0, peak_temp_rise_c=3.5)
        return SimpleNamespace(rails=[rail])

    def impedance(*args, **kwargs):
        frame = frames[-1]
        assert "高速阻抗" in frame["current_detail_zh"]
        assert frame["partial_metrics"]["worst_ir_drop_mv"] == 25
        assert frame["partial_metrics"]["worst_temp_rise_c"] == 3.5
        assert frame["partial_stages"][3]["status"] == "running"
        assert frame["partial_stages"][3]["metrics"]["rails_scanned"] == 1
        assert frame["partial_findings"][0]["rule_id"] == "GATE_MAX_IR_DROP_MV"
        assert frame["partial_waived_findings"][0]["rule_id"] == "GATE_MAX_TEMP_RISE_C"
        return {"violations_count": 2}

    def diff(*args, **kwargs):
        assert "跨分割" in frames[-1]["current_detail_zh"]
        assert frames[-1]["partial_metrics"]["impedance_violations"] == 2
        return {"summary_deltas": [{"name": "return_path_crossings", "delta": 1}]}

    monkeypatch.setattr(ci_runner, "scan_all_rails", rails)
    monkeypatch.setattr(ci_runner, "run_impedance_scan", impedance)
    monkeypatch.setattr(ci_runner, "run_board_diff", diff)
    report = ci_runner.run_ci_pipeline(
        BOARD,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=BOARD,
        now_date="2026-06-01",
        on_progress=frames.append,
        host_drc={
            "ok": True,
            "count": 1,
            "violations": [{"rule": "Clearance", "message": "0.08mm < 0.10mm"}],
        },
    )
    assert len(frames) > 12  # six stage starts + finishes, plus physical substeps
    assert report["status"] == "fail"
    assert any(
        "完整性" in f["current_detail_zh"] for f in frames if f["current_stage"] == "physics"
    )
    assert frames[0]["percent"] == 0
    assert not frames[0]["partial_metrics"]
    assert frames[0]["partial_stages"][0]["status"] == "running"
    assert frames[0]["partial_stages"][3]["status"] == "pending"
    assert frames[0]["partial_stages"][3]["metrics"] == {}
    assert any(f["partial_metrics"].get("components") == 2 for f in frames[:-1])
    assert {f["completed_stages"] for f in frames} == set(range(7))
    for key in ("elapsed_ms", "percent", "completed_stages"):
        values = [f[key] for f in frames]
        assert values == sorted(values)
    estimates = [f["eta_ms"] for f in frames[:-1]]
    assert all(t >= 0 for t in estimates)
    assert estimates == sorted(estimates, reverse=True)
    assert estimates[0] > estimates[-1]
    previous_metrics: dict[str, Any] = {}
    previous_count = 0
    for seq, frame in enumerate(frames, 1):
        json.dumps(frame, allow_nan=False)
        assert frame["progress_seq"] == seq
        assert frame["current_detail_zh"]
        n = frame["completed_stages"]
        stages = frame["partial_stages"]
        assert len(stages) == len(frame["stages"]) == frame["total_stages"] == 6
        assert stages[:n] == report["stages"][:n]
        assert all(s["status"] in {"running", "pending"} for s in stages[n:])
        for stage in stages:
            assert set(stage) == set(report["stages"][0])
        flags = [f["blocks_signoff"] for f in frame["partial_findings"]]
        assert flags == sorted(flags, reverse=True)
        assert len(flags) >= previous_count
        previous_count = len(flags)
        assert previous_metrics.keys() <= frame["partial_metrics"].keys()
        previous_metrics = frame["partial_metrics"]

    last = frames[-1]
    assert last["state"] == "done" and last["percent"] == 100
    assert last["eta_ms"] is None and last["elapsed_ms"] == report["duration_ms"]
    assert last["partial_metrics"] == report["metrics"]
    assert last["partial_stages"] == report["stages"]
    assert last["partial_waived_findings"] == report["waived_findings"]
    assert last["partial_findings"] == sorted(
        report["findings"], key=lambda f: not f["blocks_signoff"]
    )
    assert "partial_stages" not in report


def test_progress_is_observational_even_if_callback_mutates_and_raises(monkeypatch):
    # Freeze only the CI clock so the entire report can be compared, including durations.
    monkeypatch.setattr(ci_runner, "time", SimpleNamespace(perf_counter=lambda: 100.0))
    manifest = default_manifest(board_path=BOARD.name)
    manifest.waivers = [
        WaiverEntry("OLD_RULE", reason="Old", approved_by="test", expires_on="2020-01-01")
    ]
    manifest.targets["pr-fast"].stages = [
        "integrity",
        "bom_netlist",
        "semantic_diff",
        "constraints",
    ]
    expected = ci_runner.run_ci_pipeline(BOARD, manifest=manifest, now_date="2026-06-01")
    snapshots = []

    def broken(frame):
        snapshots.append((frame["completed_stages"], frame["partial_stages"][2]["status"]))
        frame["partial_stages"][0]["metrics"]["components"] = -1
        frame["partial_metrics"].clear()
        frame["partial_findings"][0]["message"] = "polluted"
        raise RuntimeError("observer failed")

    actual = ci_runner.run_ci_pipeline(
        BOARD, manifest=manifest, now_date="2026-06-01", on_progress=broken
    )
    assert snapshots[-1] == (4, "skipped")
    assert len(snapshots) == 8
    assert actual == expected


def test_signoff_reuses_only_matching_inspection_and_bom(monkeypatch):
    from eprjphys.vcs import archive

    original = ci_runner.load_board
    board = original(BOARD)
    digest = ci_runner._compute_path_sha256(BOARD)
    manifest = default_manifest(board_path=BOARD.name)
    expected_bom = archive.extract_board_snapshot(BOARD)["bom"]
    calls = []

    def counted(path):
        calls.append(path)
        return original(path)

    monkeypatch.setattr(ci_runner, "load_board", counted)
    monkeypatch.setattr(archive, "load_board", counted)
    assert ci_runner._extract_bom(BOARD, board) == expected_bom
    ci_runner.run_ci_pipeline(BOARD, manifest=manifest, _inspected_board=(digest, board))
    assert not calls
    ci_runner.run_ci_pipeline(BOARD, manifest=manifest, _inspected_board=("changed", board))
    assert len(calls) == 1


def test_failed_integrity_still_finishes_skipped_stages_without_physics(monkeypatch):
    def fail_parse(*args, **kwargs):
        raise ValueError("fixture: malformed board")

    monkeypatch.setattr(ci_runner, "load_board", fail_parse)
    manifest = default_manifest(board_path=BOARD.name)
    manifest.gates.required_stages = ["integrity", "native_drc"]
    frames = []
    report = ci_runner.run_ci_pipeline(
        BOARD, manifest=manifest, target="tapeout-signoff", on_progress=frames.append
    )
    assert report["status"] == "fail"
    assert "S5:native_drc" in report["signoff"]["required_skipped"]
    assert len(frames) == 12  # six starts and six completions, no physical substeps
    assert all(f["partial_stages"][5]["required"] for f in frames)
    assert all(f["partial_stages"][0]["status"] == "fail" for f in frames[1:])
    assert frames[1]["partial_findings"][0]["blocks_signoff"]
    assert frames[-1]["completed_stages"] == 6
    assert frames[-1]["partial_stages"] == report["stages"]
    assert frames[-1]["partial_stages"][5]["status"] == "skipped"
    assert not frames[-1]["partial_stages"][5]["executed"]
    assert frames[-1]["eta_ms"] is None


def test_weighted_clock_adapts_to_elapsed_and_config():
    cfg = default_manifest().targets["tapeout-signoff"]
    fast = ci_runner._CiProgressClock(cfg, has_base=False)
    slow = ci_runner._CiProgressClock(cfg, has_base=False)
    base = ci_runner._CiProgressClock(cfg, has_base=True)
    assert base.total > fast.total
    assert fast.weights[3] > sum(fast.weights) / 2
    assert slow.measure(0, 0, 0) == fast.measure(0, 0, 0)
    pct, fast_eta = fast.measure(50, 3, 0.5)
    _, slow_eta = slow.measure(3000, 3, 0.5)
    assert 0 < pct < 100
    assert fast_eta < slow_eta
    assert slow.measure(3100, 6, 0) == (100, None)


def test_http_progress_available_while_physics_is_still_running(monkeypatch, tmp_path):
    """A deterministic pause at the solver boundary, not a race against a small board."""
    from eprjphys.core.telemetry import reset_default_tracker
    from eprjphys.server.http_bridge import create_bridge_server

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    entered, resume = threading.Event(), threading.Event()
    scan = ci_runner.scan_all_rails

    def paused_scan(*args, **kwargs):
        entered.set()
        if not resume.wait(10):
            raise TimeoutError("No progress reader")
        return scan(*args, **kwargs)

    monkeypatch.setattr(ci_runner, "scan_all_rails", paused_scan)
    board = tmp_path / BOARD.name
    board.write_bytes(BOARD.read_bytes())
    server = create_bridge_server(
        port=0, host="127.0.0.1", quiet=True, cache_dir=tmp_path / "cache"
    )
    base = f"http://127.0.0.1:{server.server_port}/api/v1/ci/"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, payload=None):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode() if payload else None,
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=10) as response:
            return json.load(response)

    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        initial = request(
            "run", {"board_path": str(board), "target": "tapeout-signoff", "async_job": True}
        )
        path = "progress?job_id=" + initial["job_id"]
        assert entered.wait(10)
        live = request(path)
        assert live["status"] == "running" and live["report"] is None
        frame = live["progress"]
        assert frame["partial_metrics"]["components"] == 2
        assert frame["partial_stages"][3]["status"] == "running"
        assert frame["partial_stages"][4]["status"] == "pending"
        assert "电源轨" in frame["current_detail_zh"]
        assert frame["eta_ms"] > 0
        assert request(path)["progress"] == frame
        resume.set()
        deadline = time.monotonic() + 20
        while (end := request(path))["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert end["status"] == "done"
        assert end["progress"]["partial_stages"] == end["report"]["stages"]
        assert end["progress"]["partial_metrics"] == end["report"]["metrics"]
        assert end["progress"]["progress_seq"] > frame["progress_seq"]
    finally:
        resume.set()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        reset_default_tracker()
