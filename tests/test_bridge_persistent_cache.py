"""Persistent bridge results: real loopback requests, vault lifetimes and audit round trips."""

from __future__ import annotations

import base64
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import pytest

from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.vault_crypto import (
    current_vault_key,
    is_sealed_bytes,
    process_vault_key,
    vault_key_scope,
)
from eprjphys.demo import demo_board_bytes
from eprjphys.server import board_studies
from eprjphys.server import http_bridge as bridge
from eprjphys.solvers.return_path import (
    BoardReturnPathCrossing,
    BoardReturnPathReport,
    ReturnPathCheckResult,
    ReturnPathIssueKind,
    SplitCrossing,
)
from test_vcs_bridge import _post_json

_HEADER = "X-EprjPhys-Vault-Key"


@pytest.fixture(autouse=True)
def _isolated_user(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "keys" / "local.key"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    monkeypatch.delenv("EPRJPHYS_CACHE_TTL_HOURS", raising=False)
    reset_default_tracker()
    yield
    reset_default_tracker()


@contextmanager
def _bridge(root: Path):
    server = bridge.create_bridge_server(host="127.0.0.1", port=0, cache_dir=root, quiet=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()

    def request(route, data, *, key=None, expected=200):
        status, _, result = _post_json(
            f"http://127.0.0.1:{server.port}",
            "/api/v1/" + route,
            data,
            headers={_HEADER: key} if key is not None else {},
        )
        assert status == expected, (route, status, result.get("error"))
        return result

    try:
        yield server, request
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def _inspect(request, key=None):
    return request(
        "inspect",
        {
            "filename": "cache-example.epro2",
            "content_base64": base64.b64encode(demo_board_bytes()).decode(),
        },
        key=key,
    )


def _audits(server):
    return server.return_path_cache, server.impedance_cache, server.layout_audit_cache


@pytest.mark.integration
@pytest.mark.watermark
def test_reopen_both_phases_and_reuse_board_audits_for_other_rail(tmp_path, monkeypatch):
    from conftest import assert_seal_valid
    root = tmp_path / "disk"
    with _bridge(root) as (server, request):
        inspected = _inspect(request)
        rails = [r["net"] for r in inspected["rails"] if r.get("analyzable")]
        token = inspected["board_token"]
        common = dict(
            board_token=token, net=rails[0], dx_mm=1.0, performance_mode=True, use_cache=True
        )
        p1 = request("analyze", dict(common, skip_board_audits=True))
        p2 = request("analyze", dict(common, skip_board_audits=False))
        assert p1["summary"]["board_audits_deferred"] is True
        assert p2["summary"].get("board_audits_deferred") is None
        assert p1["cache"]["cache_key"] != p2["cache"]["cache_key"]
        assert not p1["cache"]["hit"] and not p2["cache"]["hit"]
        assert all(c.stats()["entries"] == 1 for c in _audits(server))

    files = list(root.rglob("*.enc"))
    assert len(files) == 5 and len(list(root.glob("*.enc"))) == 2
    assert not list(root.rglob("*.tmp*"))
    for path in files:
        data = path.read_bytes()
        assert is_sealed_bytes(data) and token.encode() not in data
        assert inspected["geometry_hash"] not in str(path)
        assert b"cache-example" not in data

    def should_not_run(*args, **kwargs):
        pytest.fail("board audit recomputed instead of using the per-board disk cache")

    for name in (
        "scan_board_return_paths",
        "scan_board_impedance",
        "_run_layout_audit_with_overrides",
    ):
        monkeypatch.setattr(bridge, name, should_not_run)

    with _bridge(root) as (server, request):
        reopened = _inspect(request)
        assert reopened["board_token"] == token
        for deferred, old in ((True, p1), (False, p2)):
            fresh = request("analyze", dict(common, skip_board_audits=deferred))
            assert fresh["cache"]["source"] == "disk" and fresh["cache"]["hit"]
            assert_seal_valid(fresh, expected_surface="ext_ui")
            for name in ("heatmaps", "impedance", "layout_audit", "return_path_violations"):
                assert fresh[name] == old[name]
            assert fresh["summary"].get("board_audits_deferred", False) is deferred
        repeated = request("analyze", dict(common, skip_board_audits=False))
        assert repeated["cache"]["source"] == "memory"
        other = request("analyze", dict(common, net=rails[1]))
        assert not other["cache"]["hit"]
        assert all(c.stats()["disk_hits"] == 1 for c in _audits(server))
        assert other["impedance"] == p2["impedance"]
        assert other["layout_audit"] == p2["layout_audit"]
        cleared = request("cache/clear", {"board_token": token})
        assert cleared["cleared_analyses"] == 3
        for name in ("cleared_return_paths", "cleared_impedance", "cleared_layout_audits"):
            assert cleared[name] == 1
        assert not list(root.rglob("*.enc"))


@pytest.mark.integration
def test_header_isolation_and_clear_survive_restart(tmp_path):
    a, b = "78" * 32, "87" * 32
    root = tmp_path / "cache"
    with _bridge(root) as (_, request):
        local = _inspect(request)
        other = _inspect(request, a)
        assert local["board_token"] != other["board_token"]
        assert local["geometry_hash"] == other["geometry_hash"]
        for board, key in ((local, None), (other, a)):
            result = request("analyze", {"board_token": board["board_token"], "dx_mm": 1}, key=key)
            assert not result["cache"]["hit"]
        request("analyze", {"board_token": other["board_token"]}, key=b, expected=403)
        request("analyze", {"board_token": local["board_token"]}, key=a, expected=403)
        request("cache/clear", {"geometry_hash": local["geometry_hash"]})
    assert len(list(root.rglob("*.enc"))) == 4
    with _bridge(root) as (server, request):
        explicit = _inspect(request, a)
        assert explicit["board_token"] == other["board_token"]
        assert (
            request("analyze", {"board_token": explicit["board_token"], "dx_mm": 1}, key=a)[
                "cache"
            ]["source"]
            == "disk"
        )
        mine = _inspect(request)
        result = request("analyze", {"board_token": mine["board_token"], "dx_mm": 1})
        assert result["cache"]["source"] == "computed"
        assert all(c.stats()["disk_hits"] == 0 for c in _audits(server))
        request("cache/clear", {}, key=a)
        assert (
            request("analyze", {"board_token": mine["board_token"], "dx_mm": 1})["cache"]["source"]
            == "memory"
        )


@pytest.mark.integration
@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("override", [None, "1.5", "0", "-1", "nan"])
def test_bind_policy_and_ttl(tmp_path, monkeypatch, local, override):
    # Do not open a non-loopback listener just to check the wildcard policy.
    bind = bridge.ThreadingHTTPServer.server_bind

    def bind_only_on_localhost(self):
        self.server_address = ("127.0.0.1", 0)
        bind(self)

    monkeypatch.setattr(bridge.ThreadingHTTPServer, "server_bind", bind_only_on_localhost)
    if override is not None:
        monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", override)
    expected = (720 if local else 24) * 3600
    if override in ("1.5", "0"):
        expected = float(override) * 3600
    original = current_vault_key()
    server = bridge.create_bridge_server(
        host="localhost" if local else "0.0.0.0", port=0, cache_dir=tmp_path / "disk", quiet=True
    )
    try:
        assert server.is_loopback_bound is local
        assert server.cache_ttl_seconds == expected
        assert all(c._ttl == expected for c in (server.analysis_cache, *_audits(server)))
        key_path = tmp_path / "keys" / "local.key"
        assert key_path.is_file() is local
        if local:
            assert server.ephemeral_vault_key == key_path.read_bytes() != process_vault_key()
        else:
            assert server.ephemeral_vault_key == process_vault_key()
    finally:
        server.server_close()
    assert current_vault_key() is original


@pytest.mark.integration
def test_embedded_explicit_scope_is_not_overridden(tmp_path):
    explicit = bytes(range(32))
    with vault_key_scope(explicit), _bridge(tmp_path) as (server, _):
        assert current_vault_key() is explicit
        assert server.ephemeral_vault_key != explicit


@pytest.mark.integration
def test_creator_scope_restored_when_serving_thread_closes_socket(tmp_path):
    original = current_vault_key()
    server = bridge.create_bridge_server(host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path)

    def serve():
        try:
            server.serve_forever(poll_interval=0.02)
        finally:
            server.server_close()

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        assert current_vault_key() == server.ephemeral_vault_key
    finally:
        server.shutdown()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert current_vault_key() is original


def test_expiry_in_both_tiers_does_not_touch_other_vault(tmp_path, monkeypatch):
    key = "ab" * 32
    cache = bridge.AnalysisCache(cache_dir=tmp_path, ttl_seconds=60)
    entry = {"schema_version": bridge.CACHE_SCHEMA_VERSION, "cache_key": key, "payload": {}}
    a, b = bytes(range(32)), bytes(reversed(range(32)))
    # Keep the fake clock in sync with filesystem mtimes. If we moved it into
    # the future, even B's newly written file would appear stale on arrival.
    now = time.time() - 61
    monkeypatch.setattr(bridge.time, "time", lambda: now)
    with vault_key_scope(a):
        cache.put(key, entry)
        assert cache.get(key)[1] == "memory"
        (first_path,) = tmp_path.glob("*.enc")
        os.utime(first_path, (now, now))
    now += 61
    with vault_key_scope(b):
        cache.put(key, entry)
        assert len(list(tmp_path.glob("*.enc"))) == 2
    with vault_key_scope(a):
        assert cache.get(key)[0] is None
        assert not first_path.exists()
    with vault_key_scope(b):
        assert cache.get(key)[1] == "memory"


@pytest.mark.parametrize("suffix", ["", ":perf"])
def test_pre_merge_return_path_cache_is_ignored_after_upgrade(tmp_path, monkeypatch, suffix):
    key = "a" * 64 + suffix
    with monkeypatch.context() as old:
        old.setattr(bridge, "CACHE_SCHEMA_VERSION", f"{bridge.__version__}:bridge_v9")
        cache = bridge._ReturnPathCache(cache_dir=tmp_path)
        report = BoardReturnPathReport("board", ["USB_N"], [], [], [], {})
        cache.put(key, report)
        assert cache.flush()
        assert bridge._ReturnPathCache(cache_dir=tmp_path).get(key) == report
    assert bridge._ReturnPathCache(cache_dir=tmp_path).get(key) is None


def test_audit_codec_and_clear_include_performance_suffixed_key(tmp_path):
    points = (1.0, 2.0), (4.0, 5.0)
    split = SplitCrossing(*points, 4.2, points[0])
    trace = ReturnPathCheckResult("CLK", "T", "B", 5.0, 4.2, 0.16, [split])
    crossing = BoardReturnPathCrossing(
        "CLK",
        "T",
        "B",
        ReturnPathIssueKind.LAYER_TRANSITION,
        *points,
        4.2,
        0.1,
        5.0,
        points[0],
        reference_layers_checked=("B",),
        field_result={"before": {"peak": 3.14}},
        end_ref_layer="L2",
        candidate_drill_mm=0.2,
        candidate_pad_mm=0.45,
    )
    report = BoardReturnPathReport(
        "board", ["CLK"], [trace], [crossing], [crossing], {"T": ("B",)}, via_audit=object()
    )
    cache = bridge._ReturnPathCache(cache_dir=tmp_path)
    for key in ("abc", "abc:perf", "def:perf"):
        cache.put(key, report)
    assert cache.flush()
    reopened = bridge._ReturnPathCache(cache_dir=tmp_path)
    loaded = reopened.get("abc:perf")
    assert loaded == report and asdict(loaded) == asdict(report)
    assert loaded.crossings[0].kind is ReturnPathIssueKind.LAYER_TRANSITION
    assert loaded.via_audit is None
    assert reopened.stats()["disk_hits"] == 1
    loaded.crossings[0].field_result.clear()
    assert reopened.get("abc:perf").crossings[0].field_result
    assert reopened.clear("abc") == 2
    assert reopened.get("abc:perf") is None
    assert reopened.get("def:perf") == report


def test_saved_intent_is_scoped_by_vault_not_just_the_document():
    cache = bridge.BoardCache()
    with vault_key_scope(bytes(range(32))):
        intent = bridge.PowerIntent()
        cache.remember_saved_intent("one-document", intent, {"power": {"v": 5}}, "intent-a")
        with vault_key_scope(bytes(reversed(range(32)))):
            assert cache.get_saved_intent("one-document") is None
            cache.remember_saved_intent("one-document", bridge.PowerIntent(), {}, "intent-b")
            cache.clear()
            assert cache.get_saved_intent("one-document") is None
        assert cache.get_saved_intent("one-document") == (intent, {"power": {"v": 5}}, "intent-a")


def test_clear_waits_for_deferred_write_and_zero_disables_reuse(tmp_path):
    key = "cb" * 32
    record = {
        "schema_version": bridge.CACHE_SCHEMA_VERSION,
        "cache_key": key,
        "geometry_hash": "board-a",
        "payload": {"summary": {"board_audits_deferred": True}, "performance_mode": True},
    }
    cache = bridge.AnalysisCache(cache_dir=tmp_path)
    cache.put(key, record)
    assert cache.clear(geometry_hash="board-a") == 1
    assert cache.flush() and not list(tmp_path.glob("*.enc"))
    assert bridge.AnalysisCache(cache_dir=tmp_path).get(key)[0] is None
    disabled = bridge.AnalysisCache(cache_dir=tmp_path, ttl_seconds=0)
    disabled.put(key, record)
    assert disabled.get(key)[0] is None
    assert not list(tmp_path.glob("*.enc"))


@pytest.mark.integration
def test_optional_study_gnd_and_clear_contract(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", "2.5")

    def study(*args, cache_dir, ttl_seconds, force_refresh):
        calls.append(("study", cache_dir, ttl_seconds, force_refresh))
        return {"ok": True}

    def gnd(*args, cache_dir, ttl_seconds, force_refresh, **kwargs):
        calls.append(("gnd", cache_dir, ttl_seconds, force_refresh))
        return {"ok": True}

    def clear(geometry_hash, *, cache_dir):
        calls.append(("clear", cache_dir, geometry_hash))

    monkeypatch.setattr(board_studies, "study_payload", study)
    monkeypatch.setattr(board_studies, "clear_board_study_cache", clear, raising=False)
    monkeypatch.setattr(bridge, "run_gnd_noise_scan", gnd)
    monkeypatch.setattr(bridge, "clear_gnd_scan_cache", clear)
    root = tmp_path / "disk"
    with _bridge(root) as (_, request):
        board = _inspect(request)
        req = {"board_token": board["board_token"], "force_refresh": True}
        request("board/readiness", req)
        request("gnd-return/scan", {**req, "dx_mm": 2.0, "n_points": 7})
        request("cache/clear", {"board_token": board["board_token"]})
    assert calls == [
        ("study", root, 9000, True),
        ("gnd", root, 9000, True),
        ("clear", root, board["geometry_hash"]),
        ("clear", root, board["geometry_hash"]),
    ]


def test_analysis_cache_stale_disk_read_does_not_overwrite_newer_put(tmp_path, monkeypatch):
    key = "cd" * 32
    old_entry = {
        "schema_version": bridge.CACHE_SCHEMA_VERSION,
        "cache_key": key,
        "payload": {"rev": 1},
    }
    new_entry = {
        "schema_version": bridge.CACHE_SCHEMA_VERSION,
        "cache_key": key,
        "payload": {"rev": 2},
    }
    seed = bridge.AnalysisCache(cache_dir=tmp_path)
    seed.put(key, old_entry)
    assert seed.flush()

    reader = bridge.AnalysisCache(cache_dir=tmp_path)
    orig_read = reader._read_disk
    entered, release = threading.Event(), threading.Event()

    def slow_read(path, expected_key=None):
        stale = orig_read(path, expected_key)
        entered.set()
        assert release.wait(timeout=5)
        return stale

    monkeypatch.setattr(reader, "_read_disk", slow_read)
    out: list[tuple] = []
    t = threading.Thread(target=lambda: out.append(reader.get(key)))
    t.start()
    try:
        assert entered.wait(timeout=5)
        reader.put(key, new_entry)
    finally:
        release.set()
    t.join(timeout=5)
    assert not t.is_alive()
    assert out == [(old_entry, "disk")]
    # Newer memory entry must not be clobbered by the stale disk read.
    got, source = reader.get(key)
    assert source == "memory" and got["payload"] == {"rev": 2}


def test_clear_operators_evicts_stitch_caches_and_saved_intents_is_bounded():
    from eprjphys.core.ir import BoardGeometry

    entry = bridge.CachedBoardEntry(
        board_token="tok",
        filename="b.epro2",
        board=BoardGeometry(name="b"),
        intent=bridge.PowerIntent(),
    )
    entry.stitch_previews["p1"] = object()
    entry.stitch_fields["m1"] = [b"compressed"]
    entry.clear_operators()
    assert not entry.stitch_previews
    assert not entry.stitch_fields

    cache = bridge.BoardCache(max_entries=2, max_saved_intents=2)
    cache.remember_saved_intent("s1", bridge.PowerIntent(), {}, "p1")
    cache.remember_saved_intent("s2", bridge.PowerIntent(), {}, "p2")
    assert cache.get_saved_intent("s1") is not None  # refresh s1 as MRU
    cache.remember_saved_intent("s3", bridge.PowerIntent(), {}, "p3")
    assert cache.get_saved_intent("s2") is None
    assert cache.get_saved_intent("s1") is not None
    assert cache.get_saved_intent("s3") is not None


def test_solver_disk_cache_zero_ttl_ignores_future_mtime_file(tmp_path):
    from eprjphys.orchestration.solver_disk_cache import SolverDiskCache

    writer = SolverDiskCache("zero_ttl", cache_dir=tmp_path, ttl_seconds=3600)
    writer.put("k", {"v": 1})
    assert writer.flush()
    (enc,) = (tmp_path / "zero_ttl").glob("*.enc")
    future = time.time() + 3600
    os.utime(enc, (future, future))

    disabled = SolverDiskCache("zero_ttl", cache_dir=tmp_path, ttl_seconds=0)
    assert disabled.get("k") == (None, "computed")


def test_large_board_worker_shutdown_does_not_deadlock_inflight_call():
    import subprocess as sp
    import sys

    from eprjphys.server.bridge.worker import _LargeBoardWorker

    worker = _LargeBoardWorker()
    started = threading.Event()

    def _spawn_sleeper():
        proc = sp.Popen(
            [sys.executable, "-u", "-c", "import time; time.sleep(30)"],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
        )
        worker._proc = proc
        started.set()
        return proc

    worker._ensure_proc_locked = _spawn_sleeper  # type: ignore[method-assign]
    fut = worker.submit("pinout", b"", "x.epro2", None)
    assert started.wait(timeout=5)
    worker.shutdown()
    with pytest.raises((EOFError, OSError, RuntimeError)):
        fut.result(timeout=5.0)


def test_scheduler_cancelled_mid_run_raises_even_if_fn_returns():
    from eprjphys.server.jobs import JobRejectedError, Scheduler

    sched = Scheduler()

    # 1. Individually cancellable job (external cancel_event set mid-run).
    cancel = threading.Event()
    entered, release = threading.Event(), threading.Event()

    def work():
        entered.set()
        assert release.wait(timeout=5)
        return {"ok": True}

    errors: list[BaseException] = []

    def run_single():
        try:
            sched.run("peer-1", "task", work, "interactive", cancel_event=cancel)
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_single)
    t1.start()
    assert entered.wait(timeout=5)
    cancel.set()
    release.set()
    t1.join(timeout=5)
    assert len(errors) == 1
    assert isinstance(errors[0], JobRejectedError) and str(errors[0]) == "CANCELLED"

    # 2. Coalesced job force-cancelled mid-run: both leader and follower raise CANCELLED.
    entered.clear()
    release.clear()
    errors.clear()

    def run_coalesced(owner: str):
        try:
            sched.run(owner, "task", work, "interactive", key="same")
        except BaseException as exc:
            errors.append(exc)

    tl = threading.Thread(target=run_coalesced, args=("peer-1",))
    tl.start()
    assert entered.wait(timeout=5)
    tf = threading.Thread(target=run_coalesced, args=("peer-2",))
    tf.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        running = sched.running
        if running is not None and running.subscribers.get("peer-2", 0) > 0:
            break
        time.sleep(0.01)
    assert sched.running is not None
    assert sched.cancel("peer-1", job_id=sched.running.id, force=True) is True
    release.set()
    tl.join(timeout=5)
    tf.join(timeout=5)
    assert len(errors) == 2
    assert all(isinstance(e, JobRejectedError) and str(e) == "CANCELLED" for e in errors)


def test_stamp_performance_metadata_does_not_mutate_shared_summary():
    from eprjphys.core.performance_mode import compute_performance_budget
    from eprjphys.server.bridge.common import _stamp_performance_metadata

    shared_summary = {"max_drop_mv": 12.3}
    payload = {"summary": shared_summary}
    budget = compute_performance_budget(enabled=True)
    _stamp_performance_metadata(payload, budget)
    assert "performance_mode" not in shared_summary
    assert payload["summary"]["performance_mode"] is True
    assert payload["performance_mode"] is True


def test_clear_operators_clears_scene_bytes_bundles_patches_and_releases_grid():
    import gc
    import weakref

    from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment

    class _DummyGrid:
        pass

    class _DummyBundle:
        def __init__(self, grid: _DummyGrid) -> None:
            self._grid = grid

    traces = [
        TraceSegment(
            net=f"NET_{i}",
            layer="F.Cu",
            start_mm=(float(i), 0.0),
            end_mm=(float(i), 10.0),
            width_mm=0.25,
        )
        for i in range(25)
    ]
    board = BoardGeometry(
        name="b",
        stackup=[StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6)],
        traces=traces,
    )
    entry = bridge.CachedBoardEntry(
        board_token="tok-clear",
        filename="b.epro2",
        board=board,
        intent=bridge.PowerIntent(),
        _sealed_raw=b"sealed-bytes",
        last_inspect_payload={"ok": True, "board_token": "tok-clear"},
    )

    raw_bytes, is_gz = entry.pcb_scene_bytes(enveloped=False, gzip_encoded=False)
    gz_bytes, is_gz_true = entry.pcb_scene_bytes(enveloped=False, gzip_encoded=True)
    assert not is_gz and len(raw_bytes) > 1024
    assert is_gz_true and len(gz_bytes) > 0
    assert entry._scene is not None
    assert len(entry._scene_raw_bytes) == 1
    assert len(entry._scene_gzip_bytes) == 1

    grid = _DummyGrid()
    grid_ref = weakref.ref(grid)
    bundle = _DummyBundle(grid)
    entry.discretizations[(0.5, 500_000, None)] = grid  # type: ignore[assignment]
    entry.set_last_bundle("VCC_3V3", bundle)  # type: ignore[arg-type]
    entry.set_last_patches("VCC_3V3", [{"patch_id": "p1"}])
    del grid, bundle

    cleared_count = entry.clear_operators()
    gc.collect()

    assert cleared_count == 1
    assert entry._scene is None
    assert entry._scene_raw_bytes == {}
    assert entry._scene_gzip_bytes == {}
    assert entry.last_bundles == {}
    assert entry.last_patches == {}
    assert entry.discretizations == {}
    assert grid_ref() is None
    # Parsed board snapshot fields remain intact for clear_boards=False.
    assert entry.board is board
    assert entry._sealed_raw == b"sealed-bytes"
    assert entry.last_inspect_payload == {"ok": True, "board_token": "tok-clear"}


def test_expire_rail_results_clears_last_bundles_and_last_patches():
    import gc
    import weakref

    from eprjphys.core.ir import BoardGeometry

    class _DummyGrid:
        pass

    class _DummyBundle:
        def __init__(self, grid: _DummyGrid) -> None:
            self._grid = grid

    entry = bridge.CachedBoardEntry(
        board_token="tok-ttl",
        filename="b.epro2",
        board=BoardGeometry(name="b"),
        intent=bridge.PowerIntent(),
    )
    grid = _DummyGrid()
    grid_ref = weakref.ref(grid)
    bundle = _DummyBundle(grid)
    entry.set_last_bundle("VCC_5V", bundle)  # type: ignore[arg-type]
    entry.set_last_patches("VCC_5V", [{"patch_id": "p1"}])
    del grid, bundle

    # Before TTL expiry, entries remain cached.
    entry.expire_rail_results(ttl=3600.0)
    assert entry.get_last_bundle("VCC_5V") is not None
    assert entry.get_last_patches("VCC_5V") == [{"patch_id": "p1"}]

    # After TTL expiry, bundles and patches are cleared and pinned grids released.
    entry._rail_epoch -= 10.0
    entry.expire_rail_results(ttl=5.0)
    gc.collect()

    assert entry.last_bundles == {}
    assert entry.last_patches == {}
    assert grid_ref() is None


def test_last_bundles_and_last_patches_are_lru_bounded_to_8_nets():
    from eprjphys.core.ir import BoardGeometry

    entry = bridge.CachedBoardEntry(
        board_token="tok-lru",
        filename="b.epro2",
        board=BoardGeometry(name="b"),
        intent=bridge.PowerIntent(),
    )
    for i in range(8):
        net = f"RAIL_{i}"
        entry.set_last_bundle(net, f"bundle-{i}")  # type: ignore[arg-type]
        entry.set_last_patches(net, [{"patch_id": f"p-{i}"}])

    # Refresh RAIL_0 as MRU so RAIL_1 and RAIL_2 are evicted next.
    assert entry.get_last_bundle("RAIL_0") == "bundle-0"
    assert entry.get_last_patches("RAIL_0") == [{"patch_id": "p-0"}]

    for i in (8, 9):
        net = f"RAIL_{i}"
        entry.set_last_bundle(net, f"bundle-{i}")  # type: ignore[arg-type]
        entry.set_last_patches(net, [{"patch_id": f"p-{i}"}])

    assert len(entry.last_bundles) == 8
    assert len(entry.last_patches) == 8
    assert "RAIL_1" not in entry.last_bundles
    assert "RAIL_2" not in entry.last_bundles
    assert "RAIL_1" not in entry.last_patches
    assert "RAIL_2" not in entry.last_patches
    for kept in ("RAIL_0", "RAIL_3", "RAIL_4", "RAIL_5", "RAIL_6", "RAIL_7", "RAIL_8", "RAIL_9"):
        assert kept in entry.last_bundles
        assert kept in entry.last_patches


def test_analysis_cache_put_and_clear_release_mutation_lock_during_disk_io(tmp_path, monkeypatch):
    cache = bridge.AnalysisCache(cache_dir=tmp_path, max_entries=16, max_disk_entries=16)
    va, vb = bytes(range(32)), bytes(reversed(range(32)))

    k_hot = "11" * 32
    k_write = "22" * 32
    hot_entry = {
        "schema_version": bridge.CACHE_SCHEMA_VERSION,
        "cache_key": k_hot,
        "geometry_hash": "g-hot",
        "payload": {"ok": True},
    }
    write_entry = {
        "schema_version": bridge.CACHE_SCHEMA_VERSION,
        "cache_key": k_write,
        "geometry_hash": "g-write",
        "payload": {"ok": True},
    }

    with vault_key_scope(vb):
        cache.put(k_hot, hot_entry)

    # 1. Verify AnalysisCache.put does NOT hold _mutation_lock during _write_disk_file or _prune_disk_locked.
    orig_write = cache._write_disk_file
    orig_prune = cache._prune_disk_locked
    write_saw_unlocked = False
    prune_saw_unlocked = False

    def checked_write(path, cache_key, entry, vault_key):
        nonlocal write_saw_unlocked
        assert not cache._mutation_lock.locked(), "put() must not hold _mutation_lock during _write_disk_file"
        write_saw_unlocked = True
        return orig_write(path, cache_key, entry, vault_key)

    def checked_prune():
        nonlocal prune_saw_unlocked
        assert not cache._mutation_lock.locked(), "put() must not hold _mutation_lock during _prune_disk_locked"
        prune_saw_unlocked = True
        return orig_prune()

    monkeypatch.setattr(cache, "_write_disk_file", checked_write)
    monkeypatch.setattr(cache, "_prune_disk_locked", checked_prune)
    with vault_key_scope(va):
        cache.put(k_write, write_entry)
    assert write_saw_unlocked and prune_saw_unlocked

    # 2. Verify AnalysisCache.clear does NOT hold _mutation_lock during _read_disk,
    #    allowing concurrent memory hits to complete without stalling.
    assert cache._dir_state is not None
    with cache._dir_state.lock:
        cache._dir_state.index.clear()

    entered, release = threading.Event(), threading.Event()
    orig_read = cache._read_disk

    def blocking_read(path, expected=None):
        assert not cache._mutation_lock.locked(), "clear() must not hold _mutation_lock during _read_disk"
        entered.set()
        assert release.wait(timeout=5.0)
        return orig_read(path, expected)

    monkeypatch.setattr(cache, "_read_disk", blocking_read)
    cleared_counts: list[int] = []

    def do_clear():
        with vault_key_scope(va):
            cleared_counts.append(cache.clear(geometry_hash="g-write"))

    t = threading.Thread(target=do_clear, daemon=True)
    t.start()
    try:
        assert entered.wait(timeout=5.0)
        with vault_key_scope(vb):
            val, src = cache.get(k_hot)
            assert val == hot_entry and src == "memory"
    finally:
        release.set()
        t.join(timeout=5.0)
    assert not t.is_alive()
    assert cleared_counts == [1]


def test_analysis_cache_prune_uses_metadata_index_to_skip_header_decryption(tmp_path, monkeypatch):
    cache = bridge.AnalysisCache(cache_dir=tmp_path, max_entries=8, max_disk_entries=4)
    va, vb = bytes(range(32)), bytes(reversed(range(32)))

    with vault_key_scope(vb):
        for i in range(3):
            k = f"b{i:063x}"
            cache.put(
                k,
                {
                    "schema_version": bridge.CACHE_SCHEMA_VERSION,
                    "cache_key": k,
                    "geometry_hash": f"gb-{i}",
                    "payload": {"v": i},
                },
            )
    with vault_key_scope(va):
        for i in range(5):
            k = f"a{i:063x}"
            cache.put(
                k,
                {
                    "schema_version": bridge.CACHE_SCHEMA_VERSION,
                    "cache_key": k,
                    "geometry_hash": f"ga-{i}",
                    "payload": {"v": i},
                },
            )

    owns_calls = 0
    orig_owns = cache._owns_path

    def counting_owns(path):
        nonlocal owns_calls
        owns_calls += 1
        return orig_owns(path)

    monkeypatch.setattr(cache, "_owns_path", counting_owns)

    # All files were written via put() and are indexed: pruning must skip _owns_path.
    with vault_key_scope(va), cache._disk_prune_lock:
        cache._prune_disk_locked()
    assert owns_calls == 0

    # After clearing the in-memory index (cold restart), the first prune indexes
    # ownership once and a subsequent prune again makes zero _owns_path calls.
    assert cache._dir_state is not None
    with cache._dir_state.lock:
        cache._dir_state.index.clear()
    with vault_key_scope(va), cache._disk_prune_lock:
        cache._prune_disk_locked()
    assert owns_calls > 0
    first_scan_calls = owns_calls
    with vault_key_scope(va), cache._disk_prune_lock:
        cache._prune_disk_locked()
    assert owns_calls == first_scan_calls


def test_analysis_cache_concurrent_put_get_clear_multi_vault_isolation(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    c1 = bridge.AnalysisCache(cache_dir=tmp_path, max_entries=8, max_disk_entries=32)
    c2 = bridge.AnalysisCache(cache_dir=tmp_path, max_entries=8, max_disk_entries=32)
    va, vb = bytes(range(32)), bytes(reversed(range(32)))
    errors: list[BaseException] = []

    def worker(tid: int) -> None:
        vkey = va if tid % 2 == 0 else vb
        vname = "A" if tid % 2 == 0 else "B"
        cache = c1 if tid < 3 else c2
        try:
            with vault_key_scope(vkey):
                for step in range(20):
                    k = f"{step % 6:064x}"
                    entry = {
                        "schema_version": bridge.CACHE_SCHEMA_VERSION,
                        "cache_key": k,
                        "geometry_hash": f"g-{step % 3}",
                        "board_token": f"t-{vname}",
                        "payload": {"vault": vname, "step": step, "performance_mode": step % 2 == 0},
                    }
                    cache.put(k, entry)
                    got, _ = cache.get(k)
                    if got is not None:
                        assert got["payload"]["vault"] == vname
                    if step % 6 == 0:
                        cache.clear(geometry_hash=f"g-{step % 3}")
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(6)))
    assert not errors
    assert c1.flush() and c2.flush()

    keep_k = "ff" * 32
    with vault_key_scope(vb):
        c1.put(
            keep_k,
            {
                "schema_version": bridge.CACHE_SCHEMA_VERSION,
                "cache_key": keep_k,
                "geometry_hash": "keep-b",
                "payload": {"vault": "B"},
            },
        )
    with vault_key_scope(va):
        c1.clear()
        assert c1.flush()
        reopened = bridge.AnalysisCache(cache_dir=tmp_path)
        for i in range(6):
            assert c1.get(f"{i:064x}")[0] is None
            assert reopened.get(f"{i:064x}")[0] is None
    with vault_key_scope(vb):
        got, src = bridge.AnalysisCache(cache_dir=tmp_path).get(keep_k)
        assert got is not None and got["payload"] == {"vault": "B"} and src == "disk"


def test_analysis_stage_hits_uses_has_without_json_loads_or_dataclass_restore(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from eprjphys.core.envelope import canonical_json_fingerprint
    from eprjphys.core.ir import BoardGeometry
    from eprjphys.orchestration import bridge_cache as bc
    from eprjphys.orchestration import solver_disk_cache as sdc
    from eprjphys.server.bridge.handlers_board import (
        _audit_geometry_key,
        _BoardHandlersMixin,
        _impedance_cache_key,
        _layout_input_hash,
    )
    from eprjphys.solvers.impedance import BoardImpedanceReport

    rp_cache = bridge._ReturnPathCache(cache_dir=tmp_path)
    imp_cache = bridge._ImpedanceCache(cache_dir=tmp_path)
    layout_cache = bridge._LayoutAuditCache(cache_dir=tmp_path)

    board = BoardGeometry(name="stage-hit-board")
    intent = bridge.PowerIntent()
    entry = bridge.CachedBoardEntry(
        board_token="tok-stage",
        filename="b.epro2",
        board=board,
        intent=intent,
        geometry_hash="geom-stage-1",
    )
    audit_key = _audit_geometry_key(entry.geometry_hash, entry.intent)
    imp_key = _impedance_cache_key(audit_key)
    layout_hash = _layout_input_hash(board, entry.intent)
    limits_fp = canonical_json_fingerprint({})

    rp_cache.put(audit_key, BoardReturnPathReport("stage-hit-board", ["CLK"], [], [], [], {}))
    imp_cache.put(
        imp_key,
        BoardImpedanceReport(
            board_name="stage-hit-board",
            scanned_nets=[],
            single_ended_checks=[],
            diff_pair_checks=[],
        ),
    )
    layout_cache.put(entry.geometry_hash, layout_hash, limits_fp, {"finding_count": 0, "findings": []})

    assert rp_cache.has(audit_key) is True
    assert imp_cache.has(imp_key) is True
    assert layout_cache.has(entry.geometry_hash, layout_hash, limits_fp) is True

    dummy_handler = SimpleNamespace(
        server=SimpleNamespace(
            return_path_cache=rp_cache,
            impedance_cache=imp_cache,
            layout_audit_cache=layout_cache,
        )
    )

    def fail_called(*args, **kwargs):
        raise AssertionError("_analysis_stage_hits must not decode JSON or restore dataclasses")

    monkeypatch.setattr(sdc.json, "loads", fail_called)
    monkeypatch.setattr(bc, "_restore_trace", fail_called)
    monkeypatch.setattr(bc, "_restore_crossing", fail_called)
    monkeypatch.setattr(rp_cache, "get", fail_called)
    monkeypatch.setattr(imp_cache, "get", fail_called)
    monkeypatch.setattr(layout_cache, "get", fail_called)

    hits = _BoardHandlersMixin._analysis_stage_hits(dummy_handler, entry, {}, 0.5, None)
    assert hits == {"return_path", "impedance", "layout_audit"}

