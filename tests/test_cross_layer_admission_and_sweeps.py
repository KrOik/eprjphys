"""Cross-layer regression tests for board identity, admission and reusable operators."""

from __future__ import annotations

import json
import math
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import numpy as np
import pytest
from threadpoolctl import threadpool_info, threadpool_limits

from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.server import thermal_study
from eprjphys.server.bridge import heatmaps, worker
from eprjphys.server.bridge.cache import _ImpedanceCache
from eprjphys.server.bridge.common import BridgeValidationError, SolveSemaphore
from eprjphys.server.bridge.handlers_board import _integrity_sweep_config
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers import integrity
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import current_cancel


@pytest.fixture
def board(tmp_path):
    from bridge_helpers import KICAD_V03_BOARD

    path = tmp_path / "si.kicad_pcb"
    path.write_text(KICAD_V03_BOARD, encoding="utf-8")
    return load_kicad_board(path)


@pytest.mark.parametrize("fail", [True, False])
def test_low_memory_serial_blas_restored(fail):
    def threads():
        return [r["num_threads"] for r in threadpool_info() if r["user_api"] == "blas"]

    executor = ParallelSweepExecutor(thread_threshold=1)
    executor.available_mb = 1
    assert executor.plan(4, 500).backend == "serial"

    def batch(_, items):
        assert threads() and set(threads()) == {1}
        if fail:
            raise RuntimeError("cancelled batch")
        return items

    with threadpool_limits(4, user_api="blas"):
        before = threads()
        if fail:
            with pytest.raises(RuntimeError, match="cancelled batch"):
                executor.map_batches(batch, None, range(4), work_size=500)
        else:
            assert executor.map_batches(batch, None, range(4), work_size=500) == [[0, 1, 2, 3]]
        assert threads() == before


def test_multi_pcb_pinout_is_identical_for_path_worker_and_reopened_bytes(tmp_path):
    rows = []

    def add(kind, rid="", **body):
        header = json.dumps({"type": kind, "id": rid, "ticket": len(rows) + 1})
        rows.append(f"{header}||{json.dumps(body)}|")

    add("DOCHEAD", docType="SYMBOL", uuid="s")
    add("PIN", "pin", number="1", x=0, y=0)
    for name in ("left", "right"):
        add("DOCHEAD", docType="SCH", uuid=name)
        add("META", "m", board=f"owner-{name}")
        add("DOCHEAD", docType="SCH_PAGE", uuid=f"page-{name}")
        add("META", "m", schematic=name, title="P1")
        add("COMPONENT", "c", symbol="s", designator="C44")
        add("WIRE", "w", dots=[0, 0, 30, 0], net=name)
        add("DOCHEAD", docType="PCB", uuid=f"pcb-{name}")
        add("META", "m", board=f"owner-{name}", title=name)

    add("DOCHEAD", docType="PCB", uuid="unlinked")
    add("META", "m", title="panel")
    add("DOCHEAD", docType="PCB", uuid="no-sheet")
    add("META", "m", title="blank", board="no-schematic")
    path = tmp_path / "two.epro2"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("two.epru", "\n".join(rows) + "\n")
    raw = path.read_bytes()
    for name in ("left", "right"):
        pcb = BoardGeometry(name)
        local = extract_project_pinout(path, board=pcb, include_pcb_parity=False)
        reopened = extract_project_pinout(
            raw, filename=path.name, board=pcb, include_pcb_parity=False
        )
        isolated = worker._subproc_extract_pinout(raw, path.name, None, f"owner-{name}")
        assert isolated == local == reopened
        assert [pin.net for pin in local.iter_pins()] == [name]
    assert worker._subproc_extract_pinout(raw, path.name) is None
    for name in ("panel", "blank"):
        for source in (path, raw):
            orphan = extract_project_pinout(source, board=BoardGeometry(name))
            assert not orphan.components


@pytest.mark.parametrize("lo,hi,n", [(100, 1e9, 101), (321, 2.23e8, 83), (3, 13, 33)])
def test_panel_log_sweep_preserves_endpoints_and_count(lo, hi, n):
    original = dict(f_min_hz=lo, f_max_hz=hi, n_points=n)
    cfg = _integrity_sweep_config(original)
    assert "frequency_hz" not in original
    assert cfg["frequency_hz"] == [lo, hi]
    assert math.ceil(np.log10(hi / lo) * cfg["points_per_decade"]) + 1 == n


def test_native_sweep_compatibility_and_invalid_inputs():
    native = {"frequency_hz": [333, 3e6], "points_per_decade": 12.75}
    assert _integrity_sweep_config(native) == native
    assert _integrity_sweep_config({"f_max_hz": 1e7}, native)["frequency_hz"] == [333, 1e7]
    for config in ({"n_points": 1}, {"n_points": 21.2}, {"f_min_hz": 0}, {"f_max_hz": 80}):
        with pytest.raises(BridgeValidationError):
            _integrity_sweep_config(config)


@pytest.mark.parametrize("count", [1, 101.5, 3099])
def test_panel_sweep_reports_point_count_range(count):
    with pytest.raises(BridgeValidationError, match="n_points") as exc:
        _integrity_sweep_config({"frequency_hz": [1000, 1250000], "n_points": count})
    assert exc.value.user_message == "扫频频点数必须为 8 到 3098 之间的整数。"


@pytest.mark.integration
def test_impedance_uses_complete_rules_and_limits_only_response(tmp_path, board):
    cache = _ImpedanceCache(cache_dir=tmp_path / "cache")
    rules = dict(default_er=4.5, dp_target_ohm=90)

    def call(**overrides):
        return heatmaps._scan_board_impedance_cached(
            board, "geometry", impedance_cache=cache, **(rules | overrides)
        )

    short, hit = call(top_n=1)
    assert not hit and len(short.single_ended_checks) == 1
    full, hit = call(top_n=30)
    assert hit and len(full.single_ended_checks) == 3
    assert short.violations_count == full.violations_count
    assert short.note != full.note
    assert not call(default_er=4.6)[1]
    assert call(default_er=4.6)[1]
    assert not call(nets=[])[1]
    assert not call(nets=["USB_DP", "USB_DM"])[1]
    assert call(nets=["USB_DM", "USB_DP", "USB_DP"])[1]
    assert not call(force_refresh=True)[1]
    assert cache.flush()
    disk = _ImpedanceCache(cache_dir=tmp_path / "cache")
    restored, hit = heatmaps._scan_board_impedance_cached(
        board, "geometry", impedance_cache=disk, **rules
    )
    assert hit and len(restored.single_ended_checks) == 3
    assert disk.clear("geometry") >= 4


@pytest.mark.parametrize(
    "name,value",
    [
        ("se_target_ohm", 45),
        ("dp_target_ohm", 95),
        ("default_er", 4.5000000001),
        ("tolerance_pct", 7),
        ("max_skew_ps", 19),
        ("include_soldermask", False),
        ("detect_cpwg", False),
        ("dp_override_protocol", True),
        ("nets", []),
    ],
)
def test_impedance_key_isolation(name, value):
    options = dict(default_er=4.5, dp_target_ohm=90)
    key = heatmaps._impedance_cache_key
    assert key("g", **options) != key("g", **(options | {name: value}))


@pytest.mark.integration
def test_copper_fill_equivalent_and_invalidated_by_lattice_or_board(board):
    grid = CachedDiscretization(board, 0.5, 500000)
    names = tuple(s.name for s in board.copper_layers())
    x, y, dx = grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm

    def trial(layers=names, xx=x):
        return thermal_study._trial_copper_fill(board, grid, layers, xx, y, dx)

    def reference(layers=names, xx=x):
        return thermal_study.compute_board_thermal_copper_fill(board, layers, xx, y, dx, dx)

    fill = trial()
    assert trial() is fill and not fill.flags.writeable
    np.testing.assert_array_equal(fill, reference())
    np.testing.assert_array_equal(trial(names[::-1]), reference(names[::-1]))
    np.testing.assert_array_equal(trial(xx=x + 0.1), reference(xx=x + 0.1))
    board.traces.clear()
    assert trial() is not fill
    np.testing.assert_array_equal(trial(), reference())


@pytest.mark.integration
def test_integrity_http_preview_and_cancellation(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "cache"
    )
    server.solve_semaphore = SolveSemaphore(1)
    loop = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    loop.start()
    started = threading.Event()

    def post(path, data, request_id=None):
        headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": "pi"}
        if request_id:
            headers["X-Request-Id"] = request_id
        conn = HTTPConnection(*server.server_address[:2], timeout=7)
        try:
            conn.request("POST", "/api/v1/" + path, json.dumps(data), headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def compute(board, action, intent, config):
        assert config["frequency_hz"] == [1000, 1e6]
        assert config["points_per_decade"] == 10
        event = current_cancel.get()
        assert event is not None
        started.set()
        assert event.wait(5)
        check_solver_cancelled()
        pytest.fail("cancelled calculation returned")

    try:
        status, info = post("inspect", {"sample": "builtin"})
        assert status == 200
        args = {"board_token": info["board_token"]}
        monkeypatch.setattr(integrity, "analyze", compute)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with server.solve_semaphore:
                for action in ("autofill", "hydrate"):
                    future = pool.submit(post, "integrity", dict(args, action=action))
                    assert future.result(timeout=3)[0] == 200
            cfg = dict(f_min_hz=1000, f_max_hz=1e6, n_points=31)
            future = pool.submit(
                post, "integrity", dict(args, action="zprofile", config=cfg), "solve-pi"
            )
            assert started.wait(3)
            assert not server.solve_semaphore.acquire(blocking=False)
            assert post("jobs/cancel", dict(request_id="solve-pi"))[1]["matched"]
            status, result = future.result(timeout=2)
            assert status == 409 and result["error_code"] == "CANCELLED"
            assert server.solve_semaphore.acquire(timeout=1)
            server.solve_semaphore.release()
    finally:
        server.shutdown()
        loop.join(timeout=3)
        server.server_close()
