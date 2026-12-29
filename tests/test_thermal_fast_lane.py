"""HTTP mixed-load benchmark and scheduler isolation regressions."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Event

import pytest
from threadpoolctl import threadpool_info, threadpool_limits

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.performance_mode import (
    MAX_SOLVE_SLOTS,
    active_solve_count,
    compute_performance_budget,
    performance_budget_scope,
)
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_path
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.daemon import configure_daemon_blas_env
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.solvers.worker_runner import TerminableSolverRunner
from test_bridge_v03 import _serve


def _wait(scheduler, predicate):
    deadline = time.monotonic() + 10
    with scheduler.cv:
        while not predicate():
            assert time.monotonic() < deadline, scheduler.snapshot()
            scheduler.cv.wait(0.01)


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    path = Path(os.environ.get("FAST_LANE_BOARD", demo_board_path()))
    board = load_board(path)
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    server.scheduler.capacity = 2
    entry = CachedBoardEntry("test", path.name, board, draft_power_intent_from_board(board))
    server.board_cache.put(entry)

    def post(route, **data):
        conn = HTTPConnection(*server.server_address[:2], timeout=120)
        try:
            body = json.dumps(dict(board_token=entry.board_token, **data))
            headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": "panel"}
            conn.request("POST", "/api/v1/" + route, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    with _serve(server):
        yield server.scheduler, post


@pytest.mark.integration
def test_eleven_http_jobs(bridge, monkeypatch):
    """Saturate solve admission before submitting the real, uncached thermal POST."""
    scheduler, post = bridge
    duration = float(os.environ.get("FAST_LANE_SWEEP_SECONDS", "0.12"))
    ref = os.environ.get("FAST_LANE_DEVICE", "U1")
    params = dict(devices=[dict(refdes=ref, dissipation_w=0.15)], force_refresh=True)
    start = time.perf_counter()
    status, reference = post("board/thermal", **params)
    solo = time.perf_counter() - start
    assert status == 200, reference
    release = Event()
    starts = []
    original = scheduler.on_job_start

    def record(job):
        if job.label == "thermal":
            starts.append((job.started - job.created, len(scheduler.waiting)))
        original(job)

    def sweep(board, action, *, intent, config):
        assert release.wait(10)
        time.sleep(duration)
        return {"ok": True, "index": config["index"]}

    monkeypatch.setattr(scheduler, "on_job_start", record)
    monkeypatch.setattr("eprjphys.pipeline.run_integrity", sweep)
    with ThreadPoolExecutor(11) as pool:
        try:
            heavy = [
                pool.submit(post, "integrity", action="crosstalk", config={"index": i})
                for i in range(10)
            ]
            _wait(scheduler, lambda: len(scheduler.active) + len(scheduler.waiting) == 10)
            start = time.perf_counter()
            quick = pool.submit(post, "board/thermal", **params)
            _wait(scheduler, lambda: starts or any(j.label == "thermal" for j in scheduler.waiting))
        finally:
            release.set()
        status, thermal = quick.result(timeout=115)
        latency = time.perf_counter() - start
        assert status == 200, thermal
        assert thermal["peak_temp_c"] == pytest.approx(reference["peak_temp_c"])
        for i, future in enumerate(heavy):
            status, result = future.result(timeout=115)
            assert status == 200 and result["index"] == i
    assert not scheduler.snapshot()["items"]
    wait, pending = starts[0]
    print(
        f"11/11 solo={solo:.4f}s queue={wait:.4f}s http={latency:.4f}s "
        f"all={time.perf_counter() - start:.4f}s pending_at_thermal_start={pending}"
    )
    assert pending >= 8


@pytest.mark.integration
def test_http_replaces_only_queued_same_view(bridge, monkeypatch):
    scheduler, post = bridge
    release = Event()
    seen = []

    def trial(board, data, *args, **kwargs):
        assert "priority" not in data and "supersede_key" not in data
        seen.append(data["watts"])
        assert release.wait(10)
        return {"watts": data["watts"]}

    monkeypatch.setattr("eprjphys.server.thermal_study.cached_thermal_trial", trial)

    def request(watts, stage="temperature", priority="interactive"):
        return post(
            "board/thermal", supersede_key="view", stage=stage, priority=priority, watts=watts
        )

    with ThreadPoolExecutor(4) as pool:
        try:
            running = pool.submit(request, 1)
            _wait(scheduler, lambda: seen == [1])
            old = pool.submit(request, 2)
            _wait(scheduler, lambda: len(scheduler.waiting) == 1)
            second_stage = pool.submit(request, 3, "resistance", "normal")
            _wait(scheduler, lambda: len(scheduler.waiting) == 2)
            newest = pool.submit(request, 4)
            status, body = old.result(timeout=3)
            assert status == 409 and body["error_code"] == "CANCELLED"
            assert seen == [1]
        finally:
            release.set()
        for future, watts in ((running, 1), (second_stage, 3), (newest, 4)):
            status, result = future.result(timeout=5)
            assert status == 200 and result["watts"] == watts
    assert seen == [1, 4, 3]
    assert not scheduler.snapshot()["items"]


def test_distinct_boards_clients_views_vaults_and_unkeyed_requests():
    scheduler = Scheduler(capacity=2)
    release = Event()

    def submit(index, board="a", key="view", client="panel", vault=bytes(32)):
        with vault_key_scope(vault):
            return scheduler.run(
                client,
                "thermal",
                lambda: index,
                payload=dict(board_token=board, supersede_key=key),
            )

    with ThreadPoolExecutor(10) as pool:
        try:
            blocker = pool.submit(scheduler.run, "x", "thermal", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            jobs = [
                pool.submit(submit, 1),
                pool.submit(submit, 2, board="b"),
                pool.submit(submit, 3, key="other"),
                pool.submit(submit, 4, client="other"),
                pool.submit(submit, 5, vault=bytes(range(32))),
                pool.submit(submit, 6, key=None),
                pool.submit(submit, 7, key=None),
            ]
            _wait(scheduler, lambda: len(scheduler.waiting) == 7)
            latest = pool.submit(submit, 8)
            with pytest.raises(JobRejectedError, match="CANCELLED"):
                jobs[0].result(timeout=3)
        finally:
            release.set()
        assert blocker.result(timeout=5)
        assert [f.result(timeout=5) for f in jobs[1:] + [latest]] == list(range(2, 9))


@pytest.mark.parametrize(
    "options",
    [
        {"priority": "bulk"},
        {"priority": "normal"},
        {"batch": True},
        {"mesh_check": True},
        {"dx_mm": 0.25},
        {"joule": True},
        {"adaptive": True},
    ],
)
def test_heavy_trials_cannot_take_reserved_slot_or_supersede(options):
    scheduler = Scheduler(capacity=1)
    release = Event()
    payload = dict(board_token="a", supersede_key="view", priority="interactive") | options
    with ThreadPoolExecutor(4) as pool:
        try:
            busy = pool.submit(scheduler.run, "panel", "integrity", release.wait, "interactive")
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            jobs = [
                pool.submit(scheduler.run, "panel", "thermal", lambda: 1, payload=payload)
                for _ in range(2)
            ]
            _wait(scheduler, lambda: len(scheduler.waiting) == 2)
            assert all(
                j.resource == "solve" and not j.cancelled.is_set() for j in scheduler.waiting
            )
            quick = pool.submit(scheduler.run, "panel", "thermal", lambda: 42)
            assert quick.result(timeout=3) == 42
        finally:
            release.set()
        assert busy.result() and all(f.result() == 1 for f in jobs)


def test_write_barrier_and_background_progress_during_fast_burst():
    scheduler = Scheduler(capacity=1)
    release, write, fast, background = Event(), Event(), Event(), Event()
    with ThreadPoolExecutor(12) as pool:
        try:
            first = pool.submit(scheduler.run, "panel", "thermal", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            barrier = pool.submit(scheduler.run, "b", "update", write.wait, "write")
            _wait(scheduler, lambda: len(scheduler.waiting) == 1)
            burst = [pool.submit(scheduler.run, "panel", "thermal", fast.wait) for _ in range(8)]
            _wait(scheduler, lambda: len(scheduler.waiting) == 9)
            release.set()
            _wait(scheduler, lambda: scheduler.running and scheduler.running.lane == "write")
            assert len(scheduler.active) == 1
            write.set()
            _wait(scheduler, lambda: len(scheduler.waiting) == 7)
            bulk = pool.submit(scheduler.run, "b", "integrity", background.set)
            assert background.wait(3)
            assert not any(f.done() for f in burst)
        finally:
            release.set()
            write.set()
            fast.set()
        assert first.result() and barrier.result() and all(f.result() for f in burst)
        bulk.result()
    assert not scheduler.snapshot()["items"]


@pytest.mark.integration
def test_numeric_limits_and_context_restoration(monkeypatch):
    scheduler = Scheduler(capacity=2)
    runner = TerminableSolverRunner()
    budget = compute_performance_budget()
    names = ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "BLIS_NUM_THREADS")
    for name in names:
        monkeypatch.setenv(name, "128")
    inherited = dict(os.environ)
    inherited["MKL_NUM_THREADS"] = "1"
    configure_daemon_blas_env(inherited, max_threads=2)
    assert inherited["MKL_NUM_THREADS"] == "1"
    assert all(int(inherited[name]) <= 2 for name in names)
    release = Event()

    def blas():
        return [p["num_threads"] for p in threadpool_info() if p["user_api"] == "blas"]

    def fast():
        assert active_solve_count.get()() == 2
        assert all(n == 1 for n in blas())
        env = runner._build_env()
        assert all(env[name] == "1" for name in names)
        env = runner._build_env(performance_budget=budget)
        assert all(int(env[name]) <= max(1, budget.cpu_threads // 2) for name in names)
        raise RuntimeError("trial failed")

    with threadpool_limits(3, user_api="blas"), ThreadPoolExecutor(1) as pool:
        before = blas()
        try:
            heavy = pool.submit(scheduler.run, "b", "integrity", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            with pytest.raises(RuntimeError, match="trial failed"):
                scheduler.run("panel", "thermal", fast)
            assert blas() == before
            assert active_solve_count.get() is None
            assert all(os.environ[name] == "128" for name in names)
        finally:
            release.set()
        assert heavy.result()


@pytest.mark.integration
def test_maximum_performance_load_reserves_a_physical_permit(bridge):
    scheduler, _ = bridge
    scheduler.capacity = MAX_SOLVE_SLOTS
    limits = scheduler.limits()
    assert limits["fast"] == 1 and limits["performance"] == MAX_SOLVE_SLOTS - 1
    release = Event()

    def heavy():
        with performance_budget_scope(True):
            return scheduler.run("b", "gnd_return_scan", release.wait, "interactive")

    with ThreadPoolExecutor(MAX_SOLVE_SLOTS + 1) as pool:
        try:
            pending = [pool.submit(heavy) for _ in range(MAX_SOLVE_SLOTS)]
            _wait(
                scheduler,
                lambda: (
                    len(scheduler.waiting) == 1 and len(scheduler.active) == MAX_SOLVE_SLOTS - 1
                ),
            )
            preview = pool.submit(
                scheduler.run,
                "panel",
                "thermal",
                lambda: active_solve_count.get()(),
                payload={"stage": "temperature", "priority": "interactive"},
            )
            assert preview.result(timeout=3) == MAX_SOLVE_SLOTS
            assert all(not f.done() for f in pending)
        finally:
            release.set()
        assert all(f.result() for f in pending)
