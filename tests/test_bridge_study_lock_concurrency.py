"""Concurrency regression tests for split study/stitch locks and inflight deduplication."""

from __future__ import annotations

import json
import threading
import zlib
from types import SimpleNamespace

import numpy as np
import pytest

from bridge_helpers import KICAD_V03_BOARD, _http, _serve
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.orchestration import bridge_studies
from eprjphys.orchestration.bridge_cache import CachedBoardEntry
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel


def _make_entry(token: str = "tok-concurrency") -> CachedBoardEntry:
    return CachedBoardEntry(
        board_token=token,
        filename="demo.kicad_pcb",
        board=BoardGeometry(name="demo"),
        intent=PowerIntent(),
    )


def _fake_dc_trial() -> SimpleNamespace:
    return SimpleNamespace(
        baseline_drop_mv=10.0,
        updated_drop_mv=8.0,
        saved_mv=2.0,
        baseline_sink_avg_mv=9.0,
        updated_sink_avg_mv=7.5,
        baseline_loss_w=0.1,
        updated_loss_w=0.08,
        added_via_peak_a=[0.2],
        existing_via_peak_a=[],
        residual=1e-9,
    )


def _fake_return_one() -> SimpleNamespace:
    return SimpleNamespace(
        frequency_hz=1e7,
        aggressor_ids=("AGG1",),
        victim_ids=(),
        baseline_loop_ohm=np.array([0.05 + 0.01j]),
        updated_loop_ohm=np.array([0.04 + 0.01j]),
        baseline_transfer_ohm=np.zeros((0, 1), dtype=complex),
        updated_transfer_ohm=np.zeros((0, 1), dtype=complex),
        residual=1e-9,
    )


class _FakeDcStudy:
    def __init__(self, label: str, preview_hook=None) -> None:
        self.label = label
        self._model = SimpleNamespace(dx_mm=0.5)
        self._preview_hook = preview_hook

    def preview(self, via_specs, *, copper_cells=(), trace_widths_mm=()):
        if self._preview_hook is not None:
            self._preview_hook(self)
        return _fake_dc_trial()


class _FakeReturnStudy:
    def __init__(self, label: str, preview_hook=None) -> None:
        self.label = label
        self.aggressor_ids = ("AGG1",)
        self.victim_ids = ()
        self.gnd_net = "GND"
        self._setup = SimpleNamespace(mesh=SimpleNamespace(decap_specs=()))
        self._preview_hook = preview_hook

    def preview(self, *, copper_cells=(), trace_widths_mm=(), decap_models=None, vias=()):
        if self._preview_hook is not None:
            self._preview_hook(self)
        return _fake_return_one()


@pytest.mark.unit
def test_dc_via_deduplication_and_per_study_eval_lock() -> None:
    entry = _make_entry()
    build_entered = threading.Event()
    build_release = threading.Event()
    build_calls = 0

    def slow_builder() -> _FakeDcStudy:
        nonlocal build_calls
        build_calls += 1
        assert not entry.study_lock.locked(), "study_lock must not be held during study build"
        build_entered.set()
        assert build_release.wait(timeout=5.0)
        return _FakeDcStudy("k1")

    results: list[tuple[object, threading.Lock, bool]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(entry.get_or_build_dc_via_study("k1", slow_builder))
        except BaseException as exc:  # pragma: no cover - diagnostic
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t1.start()
    assert build_entered.wait(timeout=5.0)

    t2_waiting = threading.Event()
    inflight_ev = entry._dc_via_inflight["k1"]
    orig_wait = inflight_ev.wait

    def _signal_wait(timeout: float | None = None) -> bool:
        t2_waiting.set()
        return orig_wait(timeout)

    inflight_ev.wait = _signal_wait  # type: ignore[method-assign]

    t2 = threading.Thread(target=worker)
    t2.start()
    assert t2_waiting.wait(timeout=5.0), "t2 did not enter inflight wait path"

    # While t1 is building, stitch_lock and study_lock must remain free.
    assert entry.study_lock.acquire(blocking=False)
    entry.study_lock.release()
    assert entry.stitch_lock.acquire(blocking=False)
    entry.stitch_lock.release()

    build_release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert not errors
    assert build_calls == 1
    assert len(results) == 2
    studies = [r[0] for r in results]
    locks = [r[1] for r in results]
    hits = sorted(r[2] for r in results)
    assert studies[0] is studies[1]
    assert locks[0] is locks[1]
    assert hits == [False, True]
    assert not entry._dc_via_inflight


@pytest.mark.unit
def test_distinct_study_keys_run_concurrently_and_same_key_preview_is_serialized() -> None:
    entry = _make_entry()
    k1_entered = threading.Event()
    k1_release = threading.Event()
    k2_done = threading.Event()

    def build_k1() -> _FakeDcStudy:
        k1_entered.set()
        assert k1_release.wait(timeout=5.0)
        return _FakeDcStudy("k1")

    def build_k2() -> _FakeDcStudy:
        return _FakeDcStudy("k2")

    t1 = threading.Thread(target=lambda: entry.get_or_build_dc_via_study("k1", build_k1))
    t1.start()
    assert k1_entered.wait(timeout=5.0)

    def run_k2() -> None:
        study, lock, hit = entry.get_or_build_dc_via_study("k2", build_k2)
        assert hit is False
        with lock:
            study.preview([])
        k2_done.set()

    t2 = threading.Thread(target=run_k2)
    t2.start()
    # k2 must finish without waiting for k1!
    assert k2_done.wait(timeout=2.0), "Different study key stalled behind active k1 build"

    k1_release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    # Now verify two concurrent previews on the same key are serialized by its per-study lock.
    active = 0
    max_active = 0
    preview_calls = 0
    active_guard = threading.Lock()
    first_in_preview = threading.Event()
    release_preview = threading.Event()

    def checked_preview(_study) -> None:
        nonlocal active, max_active, preview_calls
        with active_guard:
            active += 1
            preview_calls += 1
            max_active = max(max_active, active)
            first = preview_calls == 1
        if first:
            first_in_preview.set()
            assert release_preview.wait(timeout=5.0)
        with active_guard:
            active -= 1

    entry.dc_via_studies["same"] = _FakeDcStudy("same", preview_hook=checked_preview)
    second_at_lock = threading.Event()

    def _eval(before_lock: threading.Event | None = None) -> None:
        study, eval_lock, hit = entry.get_or_build_dc_via_study(
            "same", lambda: _FakeDcStudy("unused")
        )
        assert hit is True
        if before_lock is not None:
            before_lock.set()
        with eval_lock:
            study.preview([])

    p1 = threading.Thread(target=_eval)
    p1.start()
    assert first_in_preview.wait(timeout=5.0)

    p2 = threading.Thread(target=_eval, args=(second_at_lock,))
    p2.start()
    assert second_at_lock.wait(timeout=5.0)
    assert p2.is_alive()
    assert max_active == 1

    release_preview.set()
    p1.join(timeout=5.0)
    p2.join(timeout=5.0)
    assert preview_calls == 2
    assert max_active == 1


@pytest.mark.unit
def test_inflight_waiter_honors_cancellation_and_builder_errors_clean_up() -> None:
    entry = _make_entry()
    build_entered = threading.Event()
    build_release = threading.Event()

    def failing_builder() -> _FakeReturnStudy:
        build_entered.set()
        assert build_release.wait(timeout=5.0)
        raise RuntimeError("boom")

    builder_err: list[BaseException] = []
    t_build = threading.Thread(
        target=lambda: _capture(
            builder_err, lambda: entry.get_or_build_return_study("ret1", failing_builder)
        )
    )
    t_build.start()
    assert build_entered.wait(timeout=5.0)

    # Cancelled waiter must raise SolverWorkerError promptly without waiting for build_release.
    cancel_ev = threading.Event()
    waiter_err: list[BaseException] = []

    def cancelled_waiter() -> None:
        tok = current_cancel.set(cancel_ev)
        try:
            entry.get_or_build_return_study("ret1", lambda: _FakeReturnStudy("unused"))
        except BaseException as exc:
            waiter_err.append(exc)
        finally:
            current_cancel.reset(tok)

    waiter_entered = threading.Event()
    inflight_ev = entry._return_inflight["ret1"]
    orig_wait = inflight_ev.wait

    def _signal_waiter(timeout: float | None = None) -> bool:
        waiter_entered.set()
        return orig_wait(timeout)

    inflight_ev.wait = _signal_waiter  # type: ignore[method-assign]

    t_wait = threading.Thread(target=cancelled_waiter)
    t_wait.start()
    assert waiter_entered.wait(timeout=5.0), "Waiter did not enter inflight wait path"
    cancel_ev.set()
    t_wait.join(timeout=2.0)
    assert not t_wait.is_alive(), "Waiter failed to honor cancellation"
    assert len(waiter_err) == 1
    assert isinstance(waiter_err[0], SolverWorkerError)
    assert waiter_err[0].error_code == "CANCELLED"

    # Unblock failing builder and verify inflight map is cleaned up (no leak).
    build_release.set()
    t_build.join(timeout=5.0)
    assert len(builder_err) == 1 and isinstance(builder_err[0], RuntimeError)
    assert not entry._return_inflight
    assert "ret1" not in entry.return_studies


@pytest.mark.unit
@pytest.mark.parametrize("invalidation_kind", ["invalidate_intent_caches", "clear_operators"])
def test_mid_build_invalidation_prevents_stale_cache_repopulation(invalidation_kind: str) -> None:
    entry = _make_entry()
    dc_entered = threading.Event()
    dc_release = threading.Event()
    ret_entered = threading.Event()
    ret_release = threading.Event()

    dc_out: list[tuple] = []
    ret_out: list[tuple] = []

    def slow_dc() -> _FakeDcStudy:
        dc_entered.set()
        assert dc_release.wait(timeout=5.0)
        return _FakeDcStudy("stale-dc")

    def slow_ret() -> _FakeReturnStudy:
        ret_entered.set()
        assert ret_release.wait(timeout=5.0)
        return _FakeReturnStudy("stale-ret")

    t_dc = threading.Thread(
        target=lambda: dc_out.append(entry.get_or_build_dc_via_study("dc1", slow_dc))
    )
    t_ret = threading.Thread(
        target=lambda: ret_out.append(entry.get_or_build_return_study("ret1", slow_ret))
    )
    t_dc.start()
    t_ret.start()
    assert dc_entered.wait(timeout=5.0)
    assert ret_entered.wait(timeout=5.0)

    gen_before = entry._study_generation
    if invalidation_kind == "invalidate_intent_caches":
        entry.invalidate_intent_caches()
    else:
        entry.clear_operators()

    assert not dc_release.is_set()
    assert not ret_release.is_set()
    assert t_dc.is_alive()
    assert t_ret.is_alive()
    assert entry._study_generation == gen_before + 1

    dc_release.set()
    ret_release.set()
    t_dc.join(timeout=5.0)
    t_ret.join(timeout=5.0)

    # Callers still received their built snapshots, but caches must NOT store stale entries.
    assert len(dc_out) == 1 and dc_out[0][0].label == "stale-dc"
    assert len(ret_out) == 1 and ret_out[0][0].label == "stale-ret"
    assert not entry.dc_via_studies
    assert not entry.return_studies
    assert not entry._dc_via_study_locks
    assert not entry._return_study_locks
    assert not entry._dc_via_inflight
    assert not entry._return_inflight


@pytest.mark.unit
def test_study_cache_eviction_limits_preserved() -> None:
    entry = _make_entry()
    for idx in range(8):
        entry.get_or_build_dc_via_study(f"dc-{idx}", lambda i=idx: _FakeDcStudy(f"dc-{i}"))
    assert len(entry.dc_via_studies) == 6
    assert len(entry._dc_via_study_locks) == 6
    assert list(entry.dc_via_studies.keys()) == [f"dc-{i}" for i in range(2, 8)]

    for idx in range(6):
        entry.get_or_build_return_study(f"ret-{idx}", lambda i=idx: _FakeReturnStudy(f"ret-{i}"))
    assert len(entry.return_studies) == 4
    assert len(entry._return_study_locks) == 4
    assert list(entry.return_studies.keys()) == [f"ret-{i}" for i in range(2, 6)]


@pytest.mark.unit
def test_preview_joint_runs_without_acquiring_study_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _make_entry()
    monkeypatch.setattr(
        bridge_studies,
        "_resolve_cached_rail_inputs",
        lambda _entry, _data: ("VCC", ["U1"], ["U2"], 3.3, 1.0),
    )

    import eprjphys.orchestration.trial_inputs as trial_inputs
    import eprjphys.patching.joint_synthesis as joint_mod

    monkeypatch.setattr(
        trial_inputs,
        "joint_inputs",
        lambda data, intent, terminals, intent_source="auto_draft": (data, {}, terminals),
    )
    monkeypatch.setattr(trial_inputs, "attach_inputs", lambda result, origins: None)
    monkeypatch.setattr(
        joint_mod,
        "plan_joint_synthesis",
        lambda board, terminals, cfg, intent=None: SimpleNamespace(report={"ok": True}),
    )

    # Explicitly hold study_lock on the calling thread; _preview_joint would deadlock if it tried
    # to acquire study_lock.
    done = threading.Event()
    out: list[dict] = []
    err: list[BaseException] = []

    with entry.study_lock:
        def _run() -> None:
            try:
                out.append(bridge_studies._preview_joint(entry, {"joint_synthesis": {}}))
            except BaseException as exc:  # pragma: no cover - diagnostic
                err.append(exc)
            finally:
                done.set()

        th = threading.Thread(target=_run)
        th.start()
        assert done.wait(timeout=2.0), "_preview_joint blocked on entry.study_lock"
        th.join(timeout=2.0)

    assert not err
    assert out and out[0]["ok"] is True
    assert out[0]["mode"] == "joint_synthesis"


@pytest.mark.integration
def test_http_bridge_stitch_map_and_cache_clear_do_not_stall_behind_active_study(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=KICAD_V03_BOARD.encode("utf-8"),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "demo_v03.kicad_pcb",
            },
        )
        assert st == 200, body.decode("utf-8", errors="replace")
        token = json.loads(body.decode("utf-8"))["board_token"]
        entry = server.board_cache.get(token)
        assert entry is not None

        # Seed a compressed stitch map under stitch_lock.
        with entry.stitch_lock:
            entry.stitch_fields["map-1"] = [zlib.compress(b"stitch-map-bytes", level=1)]

        build_entered = threading.Event()
        build_release = threading.Event()

        def fake_from_board(*args, **kwargs):
            if kwargs.get("net") == "VCC":
                build_entered.set()
                assert build_release.wait(timeout=5.0)
            return SimpleNamespace(total_sink_current=1.0, dx_mm=0.5)

        monkeypatch.setattr(
            bridge_studies.CachedDCIRModel, "from_board", staticmethod(fake_from_board)
        )
        monkeypatch.setattr(
            bridge_studies,
            "DcViaStudy",
            lambda model, net, temp_c=25.0, port_radius_mm=None: _FakeDcStudy(f"http-{net}"),
        )
        monkeypatch.setattr(
            CachedBoardEntry,
            "get_discretization",
            lambda self, *args, **kwargs: SimpleNamespace(),
        )
        monkeypatch.setattr(
            bridge_studies,
            "_resolve_cached_rail_inputs",
            lambda _entry, data: (
                str(data.get("net") or "VCC"),
                ["U1"],
                ["U2"],
                3.3,
                1.0,
            ),
        )

        def _post_with_client(url: str, payload: dict, client_id: str) -> tuple[int, dict]:
            status, _, resp_body = _http(
                url,
                method="POST",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-EprjPhys-Client-Id": client_id,
                },
            )
            return status, json.loads(resp_body.decode("utf-8"))

        study_resp: list[tuple[int, dict]] = []

        def run_slow_preview() -> None:
            study_resp.append(
                _post_with_client(
                    f"{base_url}/api/v1/study/dc-via/preview",
                    {
                        "board_token": token,
                        "net": "VCC",
                        "source_refs": ["U1"],
                        "sink_refs": ["U2"],
                        "voltage_v": 3.3,
                        "current_a": 1.0,
                        "dx_mm": 0.5,
                    },
                    "client-study",
                )
            )

        t_study = threading.Thread(target=run_slow_preview)
        t_study.start()
        assert build_entered.wait(timeout=5.0)

        try:
            # 1. Stitch map read over HTTP must return immediately while study build is blocked.
            st_map, map_payload = _post_with_client(
                f"{base_url}/api/v1/stitch/map",
                {"board_token": token, "map_id": "map-1", "index": 0},
                "client-stitch",
            )
            assert st_map == 200, map_payload
            assert map_payload["ok"] is True
            assert not build_release.is_set()
            assert t_study.is_alive()

            # 2. Preview on a different rail over HTTP must run concurrently without waiting.
            st_other, other_payload = _post_with_client(
                f"{base_url}/api/v1/study/dc-via/preview",
                {
                    "board_token": token,
                    "net": "VDD_AUX",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 1.0,
                    "dx_mm": 0.5,
                },
                "client-other-rail",
            )
            assert st_other == 200, other_payload
            assert other_payload["ok"] is True
            assert not build_release.is_set()
            assert t_study.is_alive()

            # 3. Cache clear / intent invalidation must return immediately while study is blocked.
            entry.clear_operators()
            assert not build_release.is_set()
            assert t_study.is_alive()
        finally:
            build_release.set()
            t_study.join(timeout=5.0)

        assert len(study_resp) == 1
        assert study_resp[0][0] == 200, study_resp[0][1]
        # Because clear_operators ran mid-build, the stale VCC study must not be cached.
        assert not entry.dc_via_studies


def _capture(err_list: list[BaseException], fn) -> None:
    try:
        fn()
    except BaseException as exc:
        err_list.append(exc)
