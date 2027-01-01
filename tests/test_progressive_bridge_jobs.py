"""Live loopback coverage for the opt-in progressive bridge protocol."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.vault_crypto import vault_key_fingerprint, vault_key_scope
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_bytes
from eprjphys.server import board_studies
from eprjphys.server import http_bridge as bridge
from eprjphys.server.jobs import JobRejectedError
from eprjphys.server.progressive_jobs import (
    ProgressiveJobRegistry,
    StageSpec,
    current_progressive_tracker,
)
from test_extension_and_bridge import _make_connected_epcb2_bytes

KEY = "af" * 32
FOREIGN = "be" * 32
POLL = "jobs/progress"
CANCEL = "jobs/progress/cancel"


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    instance = bridge.create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "cache"
    )
    assert isinstance(instance, ThreadingHTTPServer)
    thread = threading.Thread(
        target=instance.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield instance
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)
        reset_default_tracker()


def _request(server, path, body=None, *, key=KEY, expected=200):
    headers = {"X-EprjPhys-Client-Id": "test-client"}
    if key is not None:
        headers["X-EprjPhys-Vault-Key"] = key
    method = "GET" if body is None else "POST"
    if isinstance(body, bytes):
        headers["Content-Type"] = "application/octet-stream"
        headers["X-Filename"] = path.split("filename=")[1]
    elif body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    conn = HTTPConnection(*server.server_address[:2], timeout=30)
    try:
        conn.request(method, "/api/v1/" + path, body=body, headers=headers)
        response = conn.getresponse()
        payload = json.loads(response.read())
        assert response.status == expected, (response.status, payload)
        return payload
    finally:
        conn.close()


@pytest.fixture
def rail(server):
    token = _request(server, "inspect?filename=connected.epcb2", _make_connected_epcb2_bytes())[
        "board_token"
    ]
    return dict(
        board_token=token,
        net="VCC_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        current_a=2.0,
        voltage_v=3.3,
        dx_mm=0.5,
        top_n=3,
    )


def _progress(server, job_id, seq=0, **kwargs):
    return _request(server, f"{POLL}?job_id={job_id}&since_seq={seq}", **kwargs)


@pytest.mark.integration
def test_performance_studies_enter_solver_concurrently(server, rail, monkeypatch):
    entered = threading.Barrier(3)
    release = threading.Event()

    def study(board, intent, action, config, **kwargs):
        assert bridge.current_performance_budget()
        entered.wait(timeout=8)
        assert release.wait(8)
        return {"lanes": []} if action == "channel" else {"ics": []}

    monkeypatch.setattr(board_studies, "run_study", study)
    req = dict(board_token=rail["board_token"], performance_mode=True, force_refresh=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(_request, server, path, req)
            for path in ("power/pdntarget", "signal/channel")
        ]
        try:
            entered.wait(timeout=8)
            snapshot = server.scheduler.snapshot("test-client")
            assert snapshot["running"] == 2 and not snapshot["queued"]
            assert {j["label"] for j in snapshot["items"]} == {"pdntarget", "channel"}
        finally:
            release.set()
        assert all(job.result(timeout=5)["ok"] for job in jobs)


@pytest.mark.integration
def test_channel_cache_bypasses_running_pdn_study(server, rail, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def study(board, intent, action, config, **kwargs):
        calls.append(action)
        if action == "pdntarget":
            started.set()
            assert release.wait(15)
            return {"ics": []}
        return {"lanes": [{"nets": config["nets"]}]}

    monkeypatch.setattr(board_studies, "run_study", study)
    server.solve_semaphore = threading.Semaphore(1)
    req = dict(board_token=rail["board_token"], performance_mode=True, config={"nets": ["D+"]})
    first = _request(server, "signal/channel", req)
    assert not first["cache"]["hit"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = pool.submit(_request, server, "power/pdntarget", req)
        try:
            assert started.wait(5)
            cached = pool.submit(_request, server, "signal/channel", req).result(timeout=4)
            assert cached["cache"]["hit"] and cached["lanes"] == first["lanes"]
            assert cached["performance_mode"] and not pending.done()
            assert calls == ["channel", "pdntarget"]
            assert server.scheduler.snapshot()["queued"] == 0
        finally:
            release.set()
        assert pending.result(timeout=5)["ok"]
    refreshed = _request(server, "signal/channel", dict(req, force_refresh=True))
    assert not refreshed["cache"]["hit"] and calls[-1] == "channel"
    changed = _request(server, "signal/channel", dict(req, config={"nets": ["D-"]}))
    assert not changed["cache"]["hit"] and changed["lanes"] != first["lanes"]


@pytest.mark.integration
def test_return_filters_use_full_cached_audit_before_paging(server):
    from eprjphys.solvers.return_path import (
        BoardReturnPathCrossing,
        BoardReturnPathReport,
        ReturnPathIssueKind,
    )

    token = _request(
        server, "inspect?filename=connected.epcb2", _make_connected_epcb2_bytes(), key=None
    )["board_token"]
    crossings = [
        BoardReturnPathCrossing(
            "DP_A" if i < 200 else "DP+",
            "Top",
            "GND02",
            ReturnPathIssueKind.SPLIT_CROSSING if i == 200 else ReturnPathIssueKind.ANTIPAD_VOID,
            (i, 1),
            (i, 2),
            1.0,
            0.1,
            4.0,
            (i, 1),
        )
        for i in range(203)
    ]
    with vault_key_scope(server.ephemeral_vault_key):
        entry = server.board_cache.get(token)
        server.return_path_cache.put(
            entry.geometry_hash, BoardReturnPathReport("demo", ["DP_A", "DP+"], crossings=crossings)
        )
        entry.last_analysis_payload = {
            "summary": {"split_crossings_count": len(crossings)},
            "return_path_violations": bridge._return_violations(
                crossings[:3], bridge.PatchGenerationResult()
            ),
        }
    path = f"return-violations?board_token={token}&facets=1&net=DP%2B&kind=antipad_void"
    page = _request(server, path + "&hide_passed=1&limit=1", key=None)
    assert page["available"] == 203 and page["total"] == 2 and page["has_more"]
    assert page["nets"] == ["DP+", "DP_A"]
    assert set(page["kinds"]) == {"split_crossing", "antipad_void"}
    assert page["items"][0]["id"] == crossings[201].finding_id
    last = _request(server, path + "&offset=1&limit=1&q=gnd02", key=None)
    assert not last["has_more"] and last["items"][0]["id"] == crossings[202].finding_id
    assert _request(server, path.replace("DP%2B", "DP"), key=None)["total"] == 0

    # Verify sort_by, sort_dir, and severity query params while preserving pagination.
    sorted_asc = _request(
        server,
        f"return-violations?board_token={token}&limit=5&sort_by=net&sort_dir=asc",
        key=None,
    )
    assert sorted_asc["total"] == 203 and len(sorted_asc["items"]) == 5 and sorted_asc["has_more"]
    assert all(item["net"] == "DP+" for item in sorted_asc["items"][:3])
    assert sorted_asc["items"][3]["net"] == "DP_A"

    sorted_desc = _request(
        server,
        f"return-violations?board_token={token}&limit=5&sort_by=net&sort_dir=desc",
        key=None,
    )
    assert all(item["net"] == "DP_A" for item in sorted_desc["items"])

    sev_filtered = _request(
        server,
        f"return-violations?board_token={token}&limit=10&severity=warn",
        key=None,
    )
    assert sev_filtered["total"] >= 1
    assert all(
        str(item.get("severity_level", "")).lower() in {"warn", "warning", "medium"}
        for item in sev_filtered["items"]
    )


def _drain(server, started):
    assert started["progressive_job"] is True
    assert started["status"] == "running" and started["seq"] == 0
    assert started["progress"]["state"] == started["status"]
    assert started["progress"]["eta_ms"] is not None
    jid = started["job_id"]
    frames = []
    percent = 0
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        response = _progress(server, jid, len(frames))
        assert response["ok"] and response["job_id"] == jid
        assert response["kind"] == started["kind"]
        assert response["status"] in {"queued", "running", "done"}, response["error"]
        progress = response["progress"]
        assert progress["state"] == response["status"]
        assert percent <= progress["percent"] <= 100
        percent = progress["percent"]
        if response["status"] != "done":
            assert percent < 100
        for frame in response["deltas"]:
            assert set(frame) == {"seq", "item_key", "patch", "at_ms"}
            assert frame["seq"] == len(frames) + 1
            frames.append(frame)
        assert len(frames) == response["seq"]
        if response["status"] == "done":
            assert percent == 100 and progress["completed_items"] == progress["total_items"]
            assert progress["pending_items"] == []
            assert _progress(server, jid, len(frames))["deltas"] == []
            assert _progress(server, jid, 1)["deltas"] == frames[1:]
            return frames, response["final_meta"]
        time.sleep(0.01)
    pytest.fail(f"job did not complete: {jid}")


def _merge(frames, metadata):
    result = {"summary": {}}
    for patch in [f["patch"] for f in frames] + [metadata]:
        for name, value in patch.items():
            if name == "summary":
                result["summary"].update(value)
            else:
                result[name] = value
    return result


@pytest.mark.integration
@pytest.mark.watermark
@pytest.mark.parametrize("coupled", [False, True])
def test_analyze_stream_precedes_slow_audit_and_matches_sync(server, rail, monkeypatch, coupled):
    from conftest import assert_seal_valid
    entered, release = threading.Event(), threading.Event()
    real_layout = bridge._run_layout_audit_with_overrides

    def _slow_layout(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return real_layout(*args, **kwargs)

    monkeypatch.setattr(bridge, "_run_layout_audit_with_overrides", _slow_layout)
    request = dict(rail, coupled=coupled)
    try:
        started = _request(server, "analyze", dict(request, progressive=True))
        jid = started["job_id"]
        assert entered.wait(10), _progress(server, jid)["error"]
        partial = _progress(server, jid)
        assert partial["status"] == "running"
        keys = [row["item_key"] for row in partial["deltas"]]
        assert keys[:3] == ["grid_roles", "dc_ir_vias", "safe_current_envelope"]
        assert "rail_patches" in keys and "layout_audit" not in keys
        cold = partial["deltas"][1]["patch"]
        assert cold["heatmaps"] and cold["overloaded_vias"] and cold["findings"]
        assert cold["summary"]["max_drop_mv"] > 0
        assert all(layer["temp_c"] is None for layer in cold["heatmaps"])
        if coupled:
            assert all(
                layer["temp_c_null_reason"] == "正在迭代温升场…" for layer in cold["heatmaps"]
            )
            assert keys[3] == "thermal_coupled"
            thermal = partial["deltas"][3]["patch"]
            assert any(layer["temp_c"] for layer in thermal["heatmaps"])
            assert thermal["summary"]["peak_temp_c"] >= 25
        safe = partial["deltas"][2]["patch"]["summary"]
        assert {"safe_current_envelope", "health_basis", "overall_summary"} <= safe.keys()
        # Even while the scheduler and semaphore are occupied the control paths
        # must respond; a client id alone never grants another vault access.
        assert _progress(server, jid, key=FOREIGN, expected=404)["error_code"] == "JOB_NOT_FOUND"
        _request(server, CANCEL, {"job_id": jid}, key=FOREIGN, expected=404)
        assert _progress(server, jid)["status"] == "running"
        since = partial["seq"]
        deadline = time.monotonic() + 5
        while not {"return_path", "impedance"} <= set(keys) and time.monotonic() < deadline:
            more = _progress(server, jid, since)
            assert all("heatmaps" not in frame["patch"] for frame in more["deltas"])
            since = more["seq"]
            keys.extend(frame["item_key"] for frame in more["deltas"])
            time.sleep(0.01)
        assert {"return_path", "impedance"} <= set(keys)
        assert _progress(server, jid, since)["deltas"] == []
    finally:
        release.set()
    frames, meta = _drain(server, started)
    assert frames[-1]["item_key"] == "layout_audit"
    assert "heatmaps" not in meta
    assert sum("heatmaps" in frame["patch"] for frame in frames) == 1 + int(coupled)
    combined = _merge(frames, meta)
    assert_seal_valid(combined, expected_surface="ext_ui")
    assert combined["cached_analyses"] == 1 and combined["cached_boards"] == 1
    assert combined["provenance"]["source"] == "solved"
    assert not combined["cache"]["hit"]
    cached = _request(server, "analyze", dict(request, progressive=True))
    assert cached["status"] == "done" and "job_id" not in cached and cached["cache"]["hit"]
    assert cached["heatmaps"] == combined["heatmaps"]
    sync = _request(server, "analyze", dict(request, progressive=False, force_refresh=True))
    assert "status" not in sync and "progressive_job" not in sync
    assert combined.keys() == sync.keys()
    for k in (
        "summary",
        "roles",
        "bbox_mm",
        "layers",
        "hotspots",
        "heatmaps",
        "overloaded_vias",
        "loop_ir",
        "roi_refinement",
        "contact_calibration",
        "patches",
        "downgraded",
        "return_path_violations",
        "layout_audit",
        "impedance",
        "findings",
        "cache",
    ):
        assert combined[k] == sync[k], k


@pytest.mark.integration
@pytest.mark.watermark
def test_scan_rails_stream_and_cancel(server, rail, monkeypatch):
    from conftest import assert_seal_valid
    params = {"board_token": rail["board_token"], "progressive": True, "performance_mode": True}
    started = _request(server, "scan-rails", params)
    frames, _ = _drain(server, started)
    assert frames[0]["item_key"] == "rails_init" and frames[-1]["item_key"] == "rails_full"
    assert frames[0]["patch"]["total_rails"] >= 1
    rows = [row["patch"]["rail"] for row in frames if row["item_key"] == "rail_item"]
    assert rows
    result = frames[-1]["patch"]
    assert_seal_valid(result, expected_surface="ext_ui")
    sync = _request(server, "scan-rails", dict(params, progressive=False))
    assert result["rails"] == sync["rails"]
    assert {row["net"] for row in rows} == {row["net"] for row in sync["rails"]}
    assert [row["rank"] for row in result["rails"]] == list(range(1, len(rows) + 1))

    # Force a single slot to exercise queue cancellation even on a multi-core host.
    monkeypatch.setattr(server.scheduler, "capacity", 1)
    started_scan, release = threading.Event(), threading.Event()
    original = bridge.CachedBoardEntry.power_grid
    seen = []

    def blocked(*args, **kwargs):
        seen.append(current_progressive_tracker())
        started_scan.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(bridge.CachedBoardEntry, "power_grid", blocked)
    try:
        cached = _request(server, "scan-rails", params)
        assert cached["status"] == "done" and cached["cache_hit"] and "job_id" not in cached
        assert cached["rails"] == result["rails"] and not started_scan.is_set()
        assert verify_structured_dict(cached).surface == "ext_ui"
        jid = _request(server, "scan-rails", dict(params, force_refresh=True))["job_id"]
        assert started_scan.wait(5)
        before = server.scheduler.snapshot("test-client")
        assert before["running"] == 1
        sid = before["items"][0]["id"]
        # Legacy cancellation must not bypass vault ownership either.
        assert not _request(server, "jobs/cancel", {"id": sid}, key=FOREIGN)["ok"]
        queued = _request(server, "scan-rails", dict(params, max_rails=1))["job_id"]
        assert _progress(server, queued)["status"] == "queued"
        assert _request(server, CANCEL, {"job_id": queued})["status"] == "cancelled"
        assert _progress(server, queued)["seq"] == 0
        assert _request(server, CANCEL, {"job_id": jid})["status"] == "cancelled"
        assert seen[0].cancel_event.is_set()
        assert not server.scheduler.snapshot("test-client")["items"][0]["mine"]
        assert _progress(server, jid)["status"] == "cancelled"
        assert _request(server, CANCEL, {"job_id": jid})["status"] == "cancelled"
    finally:
        release.set()
    with server.scheduler.cv:
        assert server.scheduler.cv.wait_for(lambda: server.scheduler.running is None, timeout=5)
    assert _progress(server, jid)["status"] == "cancelled"
    assert len(seen) == 1  # the cancelled queued job never entered the solver


@pytest.mark.integration
def test_shared_scene_and_pinout_across_workspaces(server, monkeypatch):
    counts = {"scene": 0, "pins": 0}
    original_scene = bridge.build_pcb_scene
    original_pins = bridge.extract_project_pinout

    def scene(*args, **kwargs):
        counts["scene"] += 1
        return original_scene(*args, **kwargs)

    def pins(*args, **kwargs):
        counts["pins"] += 1
        return original_pins(*args, **kwargs)

    monkeypatch.setattr(bridge, "build_pcb_scene", scene)
    monkeypatch.setattr(bridge, "extract_project_pinout", pins)
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [
            pool.submit(_request, server, path, data)
            for path, data in [
                ("board/scene?board_token=" + token, None),
                ("board/scene?board_token=" + token, None),
                ("pinout/extract", {"board_token": token, "include_pcb_parity": True}),
                ("topology/extract", {"board_token": token}),
            ]
        ]
        assert all(t.result()["ok"] for t in tasks)
    assert counts == {"scene": 1, "pins": 1}
    assert tasks[0].result()["scene"] == tasks[1].result()["scene"]


@pytest.mark.integration
@pytest.mark.watermark
def test_gnd_scan_complete_and_cache(server, monkeypatch):
    from conftest import assert_seal_valid
    from eprjphys.solvers import gnd_return

    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    preview = _request(server, "gnd-return/identify", dict(board_token=token, preview=True))
    assert preview["aggressors"] and preview["primary_gnd_net"] == "GND"

    def duplicate(*args, **kwargs):
        raise AssertionError("Port detection repeated during scan")

    monkeypatch.setattr(gnd_return, "auto_identify_gnd_noise_setup", duplicate)
    data = dict(board_token=token, n_points=7, dx_mm=2.0, progressive=True)
    started = _request(server, "gnd-return/scan", dict(data, force_refresh=True))
    frames, _ = _drain(server, started)
    assert frames[-1]["item_key"] == "gnd_scan_full"
    assert frames[0]["item_key"] == "mesh_ports"
    batches = [f["patch"] for f in frames if f["item_key"] == "freq_batch"]
    assert batches and all(p["frequencies_hz"] for p in batches)
    assert all("field_snapshots" not in p for p in batches)
    _progress(server, started["job_id"], key=FOREIGN, expected=404)
    _request(server, CANCEL, {"job_id": started["job_id"]}, key=FOREIGN, expected=404)
    result = frames[-1]["patch"]
    assert result["gnd_net"] == "GND"
    assert_seal_valid(result, expected_surface="ext_ui")
    assert len(result["field_snapshots"]["frames"]) == len(result["frequencies_hz"])
    cached = _request(server, "gnd-return/scan", data)
    assert cached["status"] == "done" and cached["cache_hit"] and "job_id" not in cached
    assert cached["curves"] == result["curves"]
    assert cached["frequencies_hz"] == result["frequencies_hz"]
    assert_seal_valid(cached, expected_surface="ext_ui")


@pytest.mark.integration
def test_synchronous_preflight_and_bad_cursor(server, rail, monkeypatch):
    for path, invalid in [
        ("analyze", {"dx_mm": 0}),
        ("scan-rails", {"max_rails": -1}),
        ("gnd-return/scan", {"sweep_solver": "oops"}),
        ("gnd-return/scan", {"aggressors": []}),
        ("gnd-return/scan", {"cursor_freq_hz": "nan"}),
    ]:
        req = dict(rail, progressive=True)
        _request(server, path, dict(req, **invalid), expected=400)
        missing = _request(server, path, dict(req, board_token="evicted"), expected=404)
        assert missing["error_code"] == "BOARD_TOKEN_NOT_FOUND"
    _request(server, POLL, expected=400)
    _progress(server, "unknown", -1, expected=400)
    _progress(server, "unknown", expected=404)
    _request(server, CANCEL, {"job_id": "unknown"}, expected=404)
    original = bridge.assess_large_project
    monkeypatch.setattr(
        bridge,
        "assess_large_project",
        lambda board, **kw: original(board, bbox_mm=[0, 0, 900, 900], dx_mm=0.1),
    )
    for path in ("analyze", "scan-rails", "gnd-return/scan"):
        res = _request(
            server,
            path,
            dict(rail, progressive=True, require_large_project_confirm=True),
            expected=409,
        )
        assert res["error_code"] == "LARGE_PROJECT_CONFIRM_REQUIRED"
    assert len(server.progressive_jobs) == 0


@pytest.mark.integration
def test_ci_partial_fields_and_vault(server):
    partial = dict(
        elapsed_ms=125,
        eta_ms=340,
        partial_stages=[{"id": "S1", "status": "running"}],
        partial_findings=[{"level": "warn"}],
        partial_metrics={"components": 3},
    )
    with server._ci_jobs_lock:
        server.ci_jobs["ci1"] = dict(
            job_id="ci1",
            progress=partial,
            report=None,
            provenance=None,
            error=None,
            vault=vault_key_fingerprint(server.ephemeral_vault_key),
            status="running",
        )
    assert _request(server, "ci/progress?job_id=ci1", key=None)["progress"] == partial
    _request(server, "ci/progress?job_id=ci1", expected=404)


def test_registry_capacity_ttl_concurrency_and_replay():
    now = [1.0]
    registry = ProgressiveJobRegistry(capacity=2, ttl_s=120, clock=lambda: now[0])
    stages = [StageSpec("s", "求解", 4, 500)]
    key = bytes.fromhex(KEY)
    active = registry.create_job("analyze", key, stages)
    jid = active.job_id
    registry.update_progress(jid, "s", 0.25, "进度", done_units=1, total_units=4)
    assert registry.poll(jid, key)["progress"]["percent"] >= 25
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(lambda i: registry.emit_delta(jid, "d", {"i": i}), range(80)))
    full = registry.poll(jid, key)
    assert [item["seq"] for item in full["deltas"]] == list(range(1, 81))
    replay = registry.poll(jid, key, 41)
    assert replay["deltas"] == full["deltas"][41:]
    with pytest.raises(KeyError):
        registry.poll(jid, bytes.fromhex(FOREIGN))
    other = registry.create_job("scan-rails", key, stages)
    with pytest.raises(JobRejectedError):
        registry.create_job("analyze", key, stages)
    registry.fail(other.job_id, {"error_code": "FAILED"})
    assert registry.poll(other.job_id, key)["status"] == "error"
    third = registry.create_job("analyze", key, stages)
    with pytest.raises(KeyError):
        registry.poll(other.job_id, key)
    registry.cancel(third.job_id, key)
    registry.finish(jid, {"summary": {"n": 80}})
    assert registry.poll(jid, key)["status"] == "done"
    now[0] += 119
    assert len(registry) == 2
    now[0] += 1
    assert len(registry) == 0


@pytest.mark.integration
@pytest.mark.watermark
def test_worker_cold_dc_and_separate_cache(server, rail):
    """The opt-in path must not downgrade use_worker or leak a preview-only flag."""
    from conftest import assert_seal_valid
    # Windows cold-spawn latency under parallel CI is not what this test measures.
    request = dict(rail, coupled=True, progressive=True, use_worker=True, worker_timeout_ms=15_000)
    frames, meta = _drain(server, _request(server, "analyze", request))
    assert [f["item_key"] for f in frames[:4]] == [
        "grid_roles",
        "dc_ir_vias",
        "safe_current_envelope",
        "thermal_coupled",
    ]
    assert sum("heatmaps" in row["patch"] for row in frames) == 2
    combined = _merge(frames, meta)
    assert combined["summary"]["worker_isolated"] is True
    assert "board_audits_deferred" not in combined["summary"]
    assert_seal_valid(combined, expected_surface="ext_ui")
    cached = _request(server, "analyze", request)
    assert cached["status"] == "done" and cached["cache"]["hit"]
    assert cached["heatmaps"] == combined["heatmaps"]
    assert cached["summary"]["worker_isolated"]
    regular = _request(server, "analyze", dict(request, use_worker=False))
    other, meta = _drain(server, regular)
    assert _merge(other, meta)["summary"]["worker_isolated"] is False


def test_replay_isolated_from_mutation_and_cancel_is_terminal():
    registry = ProgressiveJobRegistry()
    key = bytes.fromhex(KEY)
    job = registry.create_job("scan-rails", key, [StageSpec("rail_scan", "扫描", 1, 180)])
    job.start("rail_scan")
    patch = {"rail": {"net": "test", "rank": 0}}
    job.emit("rail_item", patch)
    patch["rail"]["rank"] = 5
    registry.cancel(job.job_id, key)
    frozen = registry.poll(job.job_id, key)
    assert frozen["seq"] == 1 and frozen["deltas"][0]["patch"]["rail"]["rank"] == 0
    assert frozen["progress"]["eta_ms"] is None and frozen["status"] == "cancelled"
    frozen["deltas"][0]["patch"]["rail"]["rank"] = 17
    frozen["progress"]["pending_items"].clear()
    registry.finish(job.job_id, {"ok": True})
    registry.fail(job.job_id, {"error_code": "late"})
    assert registry.emit_delta(job.job_id, "late", {}) is None
    latest = registry.poll(job.job_id, key)
    assert latest["status"] == "cancelled" and latest["error"] is latest["final_meta"] is None
    assert latest["progress"]["elapsed_ms"] == frozen["progress"]["elapsed_ms"]
    assert latest["progress"]["pending_items"] == ["rail_scan"]
    assert latest["seq"] == 1 and latest["deltas"][0]["patch"]["rail"]["rank"] == 0
    assert registry.poll(job.job_id, key, 1)["deltas"] == []


@pytest.mark.integration
def test_solver_failure_after_first_frame_does_not_poison_cache(server, rail, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("expected test failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(bridge, "run_board_analysis", fail)
        req = dict(rail, progressive=True, skip_board_audits=True)
        jid = _request(server, "analyze", req)["job_id"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = _progress(server, jid)
            if result["status"] == "error":
                break
            time.sleep(0.01)
        assert result["status"] == "error"
        assert result["error"]["error_code"] == result["error"]["code"] == "SOLVER_ERROR"
        assert result["error"]["user_message"]
        assert result["progress"]["eta_ms"] is None
        assert result["final_meta"] is None and len(server.analysis_cache) == 0
        assert [f["item_key"] for f in result["deltas"]] == ["grid_roles"]
    frames, meta = _drain(server, _request(server, "analyze", req))
    assert [f["item_key"] for f in frames] == [
        "grid_roles",
        "dc_ir_vias",
        "safe_current_envelope",
        "rail_patches",
    ]
    assert _merge(frames, meta)["layout_audit"]["deferred"]


@pytest.mark.integration
def test_current_trial_matches_scan_review_signoff_and_ledger(server, rail, tmp_path):
    """One operating point, one supply drop and field rise on every surface."""
    from eprjphys.vcs.store import HardwareRepo

    board = tmp_path / "trial.epcb2"
    board.write_bytes(_make_connected_epcb2_bytes())
    repo = HardwareRepo(tmp_path)
    repo.init()
    revision = repo.commit(board, "Trial PCB")
    net = rail["net"]

    def trial(current, ambient):
        return {
            "board_token": rail["board_token"],
            "dx_mm": 0.5,
            "ambient_temp_c": ambient,
            "coupled": True,
            "intent": {
                "schema_version": 1,
                "ambient_temp_c": ambient,
                "rails": [{
                    "net": net,
                    "source_refs": ["U1"], "load_refs": ["U2"],
                    "sink_currents": {"U2": current},
                    "nominal_voltage_v": 3.3,
                    "max_current_a": current,
                }],
            },
        }

    point = trial(1.5, 55)
    single = _request(server, "analyze", dict(
        rail, current_a=1.5, coupled=True, ambient_temp_c=55,
        sink_currents={"U2": 1.5}, skip_board_audits=True,
    ))["summary"]
    assert single["current_a"] == 1.5
    scan = _request(server, "scan-rails", point)
    assert scan["ambient_temp_c"] == 55
    row = next(r for r in scan["rails"] if r["net"] == net)
    assert row["current_a"] == 1.5
    assert row["max_drop_mv"] == single["max_drop_mv"]
    assert row["peak_temp_rise_c"] == single["peak_temp_rise_c"]
    assert row["peak_temp_c"] == pytest.approx(55 + row["peak_temp_rise_c"], abs=0.02)
    assert _request(server, "scan-rails", point)["cache_hit"]
    for current, ambient in [(2, 55), (1.5, 25)]:
        other = _request(server, "scan-rails", trial(current, ambient))
        assert not other.get("cache_hit")
        assert other["rails"][0]["current_a"] == current
        assert other["rails"][0]["max_drop_mv"] != row["max_drop_mv"]
    diff = _request(server, "vcs/diff", dict(
        point, base_path=str(board), head_path=str(board), include_physics=True,
        include_impedance=False, include_return_path=False,
    ))
    attr = {a["metric"]: a["head_value"] for a in diff["physics_attribution"] if a["target"] == net}
    assert attr["ir_drop_mv"] == single["max_drop_mv"]
    assert attr["peak_temp_rise_c"] == single["peak_temp_rise_c"]
    ci = _request(server, "ci/run", dict(
        point, repo_root=str(tmp_path), board_path=str(board), target="physics-full",
        commit_id=revision["commit_id"],
        include_emitters=True,
    ))
    s3 = next(s for s in ci["report"]["stages"] if s["name"] == "physics")
    assert s3["executed"] and ci["emitters"]["pr_comment_md"]
    with vault_key_scope(bytes.fromhex(KEY)):
        ledger = repo.read_ledger(limit=1)
    for metrics in [s3["metrics"], ci["report"]["metrics"], ledger[0]["metrics"]]:
        assert metrics["worst_ir_drop_mv"] == single["max_drop_mv"]
        assert metrics["worst_temp_rise_c"] == single["peak_temp_rise_c"]

    # A client can submit a new total without knowing the individual load map.
    _request(server, "intent", dict(point, save_to_disk=False))
    updated = _request(server, "analyze", dict(
        rail, current_a=2, coupled=True, ambient_temp_c=55, skip_board_audits=True,
    ))["summary"]
    expected = _request(server, "scan-rails", trial(2, 55))["rails"][0]
    assert updated["max_drop_mv"] == expected["max_drop_mv"]
    assert updated["peak_temp_rise_c"] == expected["peak_temp_rise_c"]
    # The temporary 2 A solve must not change the stored 1.5 A intent.
    saved = _request(server, "scan-rails", {
        "board_token": rail["board_token"], "dx_mm": 0.5, "coupled": True,
    })["rails"][0]
    assert saved["current_a"] == 1.5
    assert saved["max_drop_mv"] == single["max_drop_mv"]


@pytest.mark.integration
def test_progressive_rail_scan_cache_clear_and_reproject(server, rail):
    params = dict(board_token=rail["board_token"], progressive=True, dx_mm=0.5)
    first, _ = _drain(server, _request(server, "scan-rails", params))
    assert _request(server, "scan-rails", params)["status"] == "done"
    varied, _ = _drain(server, _request(server, "scan-rails", dict(params, max_ir_drop_mv=123)))
    assert varied[-1]["patch"]["rails"][0]["max_drop_limit_mv"] == 123
    assert varied[-1]["patch"]["rails"] != first[-1]["patch"]["rails"]
    _request(server, "cache/clear", {"board_token": rail["board_token"]})
    again, _ = _drain(server, _request(server, "scan-rails", params))
    assert first[-1]["patch"]["rails"] == again[-1]["patch"]["rails"]


@pytest.mark.integration
def test_coupled_rail_reuse_skip_audits_top_n_and_timing(server, rail):
    req = dict(rail, progressive=True, coupled=True, top_n=1, skip_board_audits=True)
    first, meta = _drain(server, _request(server, "analyze", req))
    result = _merge(first, meta)
    assert result["summary"]["board_audits_deferred"] is True
    assert "return_path" not in {f["item_key"] for f in first}
    assert len(result["hotspots"]) <= 1
    cached = _request(server, "analyze", dict(req, include_timing=True, top_n=8))
    assert cached["status"] == "done" and cached["cache"]["hit"]
    assert "elapsed_ms" in cached["summary"] and "compute_elapsed_ms" in cached["cache"]
    # A rail-only cache hit is not a full board hit: complete the remaining checks.
    full, meta = _drain(server, _request(server, "analyze", dict(req, skip_board_audits=False)))
    names = [row["item_key"] for row in full]
    assert names.count("dc_ir_vias") == names.count("thermal_coupled") == 1
    assert set(names[-3:]) == {"return_path", "impedance", "layout_audit"}
    assert _merge(full, meta)["heatmaps"] == result["heatmaps"]
