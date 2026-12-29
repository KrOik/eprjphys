"""Unit and integration tests for large-project detection and Performance Mode (75% cap)."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.adapters.topology import draft_project_intent
from eprjphys.core.ir import BoardGeometry, StackupLayer
from eprjphys.core.performance_mode import (
    DEFAULT_PERF_MAX_AC_CELLS,
    DEFAULT_PERF_MAX_FIELD_CROSSINGS,
    DEFAULT_PERF_MAX_INPUT_BYTES,
    DEFAULT_PERF_MAX_OUTPUT_BYTES,
    DEFAULT_PERF_WORKER_TIMEOUT_MS,
    LARGE_COPPER_LAYERS_THRESHOLD,
    LARGE_GRID_CELLS_THRESHOLD,
    LARGE_NETS_THRESHOLD,
    LARGE_PRIMITIVES_THRESHOLD,
    PERFORMANCE_MODE_RATIO,
    assess_large_project,
    compute_performance_budget,
    current_performance_budget,
    performance_budget_scope,
)
from eprjphys.demo import demo_board_bytes
from eprjphys.pipeline import run_board_analysis
from eprjphys.server import http_bridge as http_bridge_mod
from eprjphys.server.http_bridge import (
    _build_analysis_cache_key,
    create_bridge_server,
)
from eprjphys.solvers.worker_runner import TerminableSolverRunner
from eprjphys.vcs.store import HardwareRepo

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_EPRO2 = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
PHYSICS_ANALYSIS_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "physics_analysis.js"


@contextmanager
def _running_bridge(cache_dir: Path | None = None) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        cache_dir=cache_dir,
        quiet=True,
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _post_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _post_bytes(url: str, raw: bytes, filename: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": filename,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Large-project threshold detection tests
# ---------------------------------------------------------------------------


def test_assess_large_project_small_board_is_not_large() -> None:
    counts = {
        "copper_layers": 2,
        "nets": 24,
        "traces": 120,
        "pads": 80,
        "vias": 30,
        "polygons": 4,
    }
    res = assess_large_project(counts, bbox_mm=[0.0, 0.0, 60.0, 40.0], dx_mm=0.5)
    assert res.is_large is False
    assert res.reasons_zh == ()
    assert res.copper_layers == 2
    assert res.nets == 24
    assert res.total_primitives == 234
    assert res.estimated_grid_cells == 2 * 120 * 80
    as_dict = res.to_dict()
    assert as_dict["is_large"] is False
    assert as_dict["thresholds"]["grid_cells"] == LARGE_GRID_CELLS_THRESHOLD
    assert as_dict["thresholds"]["copper_layers"] == LARGE_COPPER_LAYERS_THRESHOLD
    assert as_dict["thresholds"]["primitives"] == LARGE_PRIMITIVES_THRESHOLD
    assert as_dict["thresholds"]["nets"] == LARGE_NETS_THRESHOLD


def test_assess_large_project_grid_cells_threshold() -> None:
    counts = {
        "copper_layers": 2,
        "nets": 10,
        "traces": 20,
        "pads": 10,
        "vias": 5,
        "polygons": 2,
    }
    # 2 * ceil(300 / 0.5) * ceil(300 / 0.5) = 720,000 > 500,000
    res = assess_large_project(counts, bbox_mm=[0.0, 0.0, 300.0, 300.0], dx_mm=0.5)
    assert res.is_large is True
    assert res.estimated_grid_cells == 720_000
    assert len(res.reasons_zh) >= 1

    # Small board at 0.5 mm becomes large when user refines dx_mm to 0.1 mm:
    # 2 * ceil(60 / 0.1) * ceil(50 / 0.1) = 600,000 > 500,000
    res_fine = assess_large_project(counts, bbox_mm=[0.0, 0.0, 60.0, 50.0], dx_mm=0.1)
    assert res_fine.is_large is True
    assert res_fine.estimated_grid_cells == 600_000


def test_assess_large_project_copper_layers_threshold() -> None:
    counts = {
        "copper_layers": LARGE_COPPER_LAYERS_THRESHOLD,
        "nets": 20,
        "traces": 50,
        "pads": 20,
        "vias": 10,
        "polygons": 2,
    }
    res = assess_large_project(counts, bbox_mm=[0.0, 0.0, 40.0, 30.0], dx_mm=0.5)
    assert res.is_large is True
    assert res.copper_layers == LARGE_COPPER_LAYERS_THRESHOLD
    assert len(res.reasons_zh) >= 1


def test_assess_large_project_primitives_threshold() -> None:
    counts = {
        "copper_layers": 2,
        "nets": 40,
        "traces": 10_000,
        "pads": 3_000,
        "vias": 1_900,
        "polygons": 100,
    }
    res = assess_large_project(counts, bbox_mm=[0.0, 0.0, 40.0, 30.0], dx_mm=0.5)
    assert res.is_large is True
    assert res.total_primitives == LARGE_PRIMITIVES_THRESHOLD
    assert len(res.reasons_zh) >= 1


def test_assess_large_project_nets_threshold() -> None:
    counts = {
        "copper_layers": 2,
        "nets": LARGE_NETS_THRESHOLD,
        "traces": 100,
        "pads": 100,
        "vias": 20,
        "polygons": 2,
    }
    res = assess_large_project(counts, bbox_mm=[0.0, 0.0, 40.0, 30.0], dx_mm=0.5)
    assert res.is_large is True
    assert res.nets == LARGE_NETS_THRESHOLD
    assert len(res.reasons_zh) >= 1


def test_assess_large_project_accepts_board_geometry() -> None:
    board = BoardGeometry(
        name="six_layer_demo",
        stackup=[
            StackupLayer(name=f"L{i}", index=i, kind="copper", thickness_m=35e-6)
            for i in range(1, LARGE_COPPER_LAYERS_THRESHOLD + 1)
        ],
    )
    res = assess_large_project(board, bbox_mm=[0.0, 0.0, 50.0, 50.0], dx_mm=0.5)
    assert res.is_large is True
    assert res.copper_layers == LARGE_COPPER_LAYERS_THRESHOLD


# ---------------------------------------------------------------------------
# 2. Performance budget & ContextVar scope tests
# ---------------------------------------------------------------------------


def test_compute_performance_budget_95_percent() -> None:
    budget = compute_performance_budget(PERFORMANCE_MODE_RATIO, enabled=True)
    total_cores = os.cpu_count() or 4
    expected_threads = max(1, math.floor(total_cores * PERFORMANCE_MODE_RATIO))
    if total_cores >= 4:
        expected_threads = min(expected_threads, max(1, total_cores - 2))

    assert budget.enabled is True
    assert budget.ratio == pytest.approx(0.75)
    assert budget.cpu_total_threads == total_cores
    assert budget.cpu_threads == expected_threads
    assert budget.memory_limit_mb >= 1024
    assert 2_500_000 <= budget.max_grid_cells <= 8_000_000
    assert budget.max_ac_cells == DEFAULT_PERF_MAX_AC_CELLS
    assert budget.max_rails is None
    assert budget.max_field_crossings == DEFAULT_PERF_MAX_FIELD_CROSSINGS
    assert budget.worker_timeout_ms == DEFAULT_PERF_WORKER_TIMEOUT_MS
    assert budget.max_input_bytes == DEFAULT_PERF_MAX_INPUT_BYTES
    assert budget.max_output_bytes == DEFAULT_PERF_MAX_OUTPUT_BYTES

    pub = budget.to_public_dict()
    assert pub["ratio"] == pytest.approx(0.75)
    assert pub["cpu_threads"] == expected_threads
    assert pub["memory_limit_mb"] == budget.memory_limit_mb


def test_performance_budget_scope_lifecycle() -> None:
    assert current_performance_budget() is None

    with performance_budget_scope(False) as disabled_budget:
        assert disabled_budget is None
        assert current_performance_budget() is None

    with performance_budget_scope(True, ratio=0.95) as active_budget:
        assert active_budget is not None
        assert active_budget.enabled is True
        assert current_performance_budget() is active_budget

    assert current_performance_budget() is None


# ---------------------------------------------------------------------------
# 3. TerminableSolverRunner performance mode expansion tests
# ---------------------------------------------------------------------------


def test_worker_runner_expands_env_memory_and_timeout_in_performance_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = TerminableSolverRunner(
        default_timeout_ms=30_000,
        max_timeout_ms=60_000,
        memory_limit_mb=1024,
        max_input_bytes=4_000_000,
        max_output_bytes=2_000_000,
    )
    captured: list[dict[str, Any]] = []

    class _FakeProc:
        def __init__(self, cmd: list[str], **kwargs: Any) -> None:
            if os.name == "nt":
                assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
            captured.append({"cmd": list(cmd), "env": dict(kwargs.get("env") or {})})
            self.pid = 99999
            self.returncode = 0

        def communicate(
            self, input: bytes | None = None, timeout: float | None = None
        ) -> tuple[bytes, bytes]:
            captured[-1]["timeout"] = timeout
            return json.dumps({"ok": True, "value": {"echo": True}}).encode("utf-8"), b""

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0

        def kill(self) -> None:
            return None

    monkeypatch.setattr("eprjphys.solvers.worker_runner.subprocess.Popen", _FakeProc)
    attached_limits: list[int | None] = []

    def _fake_attach(proc: Any, memory_limit_mb: int | None) -> None:
        attached_limits.append(memory_limit_mb)
        return None

    monkeypatch.setattr("eprjphys.solvers.worker_runner._Win32JobGuard.attach", _fake_attach)

    # Default mode: single-threaded BLAS/OMP and default memory limit
    res_default = runner.run("dc_ir_25d", "solve_from_board", {"hello": 1})
    assert res_default == {"echo": True}
    default_call = captured[-1]
    assert default_call["env"]["OMP_NUM_THREADS"] == "1"
    assert default_call["env"]["OPENBLAS_NUM_THREADS"] == "1"
    assert attached_limits[-1] == 1024

    # Performance mode (95%): expanded BLAS/OMP threads, memory limit, and timeout
    with performance_budget_scope(True, ratio=0.95) as budget:
        assert budget is not None
        res_perf = runner.run(
            "dc_ir_25d",
            "solve_from_board",
            {"hello": 2},
            timeout_ms=budget.worker_timeout_ms,
        )
        assert res_perf == {"echo": True}
        perf_call = captured[-1]
        expected_threads = str(max(1, budget.cpu_threads))
        assert perf_call["env"]["OMP_NUM_THREADS"] == expected_threads
        assert perf_call["env"]["OPENBLAS_NUM_THREADS"] == expected_threads
        assert perf_call["env"]["MKL_NUM_THREADS"] == expected_threads
        assert attached_limits[-1] is not None and attached_limits[-1] >= budget.memory_limit_mb
        if "--memory-limit-mb" in perf_call["cmd"]:
            idx = perf_call["cmd"].index("--memory-limit-mb")
            assert int(perf_call["cmd"][idx + 1]) >= budget.memory_limit_mb


# ---------------------------------------------------------------------------
# 4. HTTP Bridge integration tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_analysis_cache_key_isolates_performance_mode() -> None:
    common = dict(
        geometry_hash="abc123",
        target_net="VCC_3V3",
        srcs=["U1"],
        snks=["U2"],
        explicit_sinks=True,
        voltage_v=3.3,
        current_a=1.0,
        dx_mm=0.5,
        coupled=False,
        skip_return_path=True,
        ambient_temp_c=25.0,
    )
    key_normal = _build_analysis_cache_key(**common, performance_mode=False)
    key_perf = _build_analysis_cache_key(**common, performance_mode=True)
    key_fast_p1 = _build_analysis_cache_key(**common, performance_mode=True, skip_board_audits=True)
    assert key_normal != key_perf
    assert key_fast_p1 != key_perf
    assert key_fast_p1 != key_normal


def test_run_board_analysis_skips_intent_redraft_when_endpoints_known(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    demo_path = tmp_path / "demo.epro2"
    demo_path.write_bytes(demo_board_bytes())
    board = load_board(demo_path)
    full_intent = draft_project_intent(board, demo_path)
    rail_3v3 = full_intent.get_rail("3V3")
    assert rail_3v3 is not None and rail_3v3.source_refs and rail_3v3.load_refs

    def _forbid_redraft(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("draft_project_intent should not be re-run during rail analysis")

    monkeypatch.setattr("eprjphys.pipeline.draft_project_intent", _forbid_redraft)

    # 1. Explicit source_refs + sink_refs passed (HTTP bridge path),
    #    even when the intent rail has empty load_refs.
    incomplete_rails = [
        replace(r, confirmed=False, load_refs=[]) if r.net == "3V3" else r
        for r in full_intent.rails
    ]
    partial_intent = replace(full_intent, rails=incomplete_rails)
    bundle_explicit = run_board_analysis(
        board,
        net="3V3",
        intent=partial_intent,
        source_refs=list(rail_3v3.source_refs),
        sink_refs=list(rail_3v3.load_refs),
        dx_mm=1.0,
        skip_return_path=True,
    )
    assert bundle_explicit.target_net == "3V3"

    # 2. Target rail already complete in intent, even if another unrelated rail is incomplete
    other_incomplete_rails = [
        replace(r, confirmed=False, load_refs=[]) if r.net != "3V3" else r
        for r in full_intent.rails
    ]
    mixed_intent = replace(full_intent, rails=other_incomplete_rails)
    bundle_from_intent = run_board_analysis(
        board,
        net="3V3",
        intent=mixed_intent,
        dx_mm=1.0,
        skip_return_path=True,
    )
    assert bundle_from_intent.target_net == "3V3"


@pytest.mark.integration
def test_http_bridge_skip_board_audits_and_layout_audit_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_bytes = demo_board_bytes()
    orig_layout_fn = http_bridge_mod._run_layout_audit_with_overrides
    layout_call_count = 0

    def _counted_layout_audit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal layout_call_count
        layout_call_count += 1
        return orig_layout_fn(*args, **kwargs)

    monkeypatch.setattr(
        http_bridge_mod,
        "_run_layout_audit_with_overrides",
        _counted_layout_audit,
    )

    with _running_bridge(cache_dir=tmp_path / "cache") as base_url:
        status, inspected = _post_bytes(f"{base_url}/api/v1/inspect", raw_bytes, "demo_board.epro2")
        assert status == 200
        token = inspected["board_token"]
        analyzable_rails = [r["net"] for r in inspected["rails"] if r.get("analyzable")]
        assert len(analyzable_rails) >= 2
        rail_a, rail_b = analyzable_rails[0], analyzable_rails[1]

        # (a) Phase 1: skip_board_audits=True skips return-path, impedance, and layout audit
        status_p1, res_p1 = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": rail_a,
                "dx_mm": 1.0,
                "coupled": False,
                "skip_board_audits": True,
            },
        )
        assert status_p1 == 200, f"Unexpected Phase-1 response: {res_p1}"
        assert res_p1["ok"] is True
        assert res_p1["summary"]["board_audits_deferred"] is True
        assert res_p1["return_path_violations"] == []
        assert res_p1["impedance"] is None
        assert res_p1["layout_audit"]["deferred"] is True
        assert layout_call_count == 0

        # Subsequent full Phase-2 call on the exact same rail is NOT polluted by Phase-1 cache
        status_p2, res_p2 = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": rail_a,
                "dx_mm": 1.0,
                "coupled": False,
                "skip_board_audits": False,
                "top_n": 20,
            },
        )
        assert status_p2 == 200, f"Unexpected Phase-2 response: {res_p2}"
        assert res_p2["ok"] is True
        assert res_p2["cache"]["hit"] is False
        assert res_p2["cache"]["cache_key"] != res_p1["cache"]["cache_key"]
        assert res_p2["summary"].get("board_audits_deferred") is None
        assert res_p2["impedance"] is not None
        assert res_p2["layout_audit"].get("deferred") is None
        assert layout_call_count == 1
        p2_findings_len = len(res_p2["layout_audit"]["findings"])

        # Slicing with top_n=1 must NOT mutate cached layout_audit dicts
        status_top1, res_top1 = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": rail_a,
                "dx_mm": 1.0,
                "coupled": False,
                "skip_board_audits": False,
                "top_n": 1,
            },
        )
        assert status_top1 == 200
        assert res_top1["cache"]["hit"] is True
        assert len(res_top1["layout_audit"]["findings"]) <= 1

        # (b) Second rail reuses _LayoutAuditCache without re-running layout audit
        status_rail_b, res_rail_b = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": rail_b,
                "dx_mm": 1.0,
                "coupled": False,
                "skip_board_audits": False,
                "top_n": 20,
            },
        )
        assert status_rail_b == 200
        assert res_rail_b["ok"] is True
        assert res_rail_b["cache"]["hit"] is False
        assert layout_call_count == 1
        assert len(res_rail_b["layout_audit"]["findings"]) == p2_findings_len

        # /api/v1/cache/clear clears _LayoutAuditCache
        status_clr, res_clr = _post_json(
            f"{base_url}/api/v1/cache/clear",
            {"board_token": token},
        )
        assert status_clr == 200
        assert res_clr["ok"] is True
        assert res_clr["cleared_layout_audits"] >= 1

        status_after_clr, res_after_clr = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": rail_b,
                "dx_mm": 1.0,
                "coupled": False,
                "skip_board_audits": False,
                "top_n": 20,
            },
        )
        assert status_after_clr == 200
        assert res_after_clr["cache"]["hit"] is False
        assert layout_call_count == 2


@pytest.mark.integration
def test_http_bridge_inspect_and_performance_mode_flow(tmp_path: Path) -> None:
    raw_bytes = demo_board_bytes()

    with _running_bridge(cache_dir=tmp_path / "cache") as base_url:
        # 1. /api/v1/inspect exposes large_project and host_perf_profile
        status, inspected = _post_bytes(f"{base_url}/api/v1/inspect", raw_bytes, "demo_board.epro2")
        assert status == 200
        assert inspected["ok"] is True
        token = inspected["board_token"]
        board_summary = inspected["board_summary"]
        assert "large_project" in board_summary
        assert "host_perf_profile" in board_summary
        assert board_summary["large_project"]["is_large"] is False
        assert board_summary["host_perf_profile"]["ratio"] == pytest.approx(0.75)
        assert board_summary["host_perf_profile"]["cpu_threads"] >= 1
        assert board_summary["host_perf_profile"]["memory_limit_mb"] >= 1024

        # 2. Normal /api/v1/analyze vs performance_mode=True /api/v1/analyze cache isolation
        status_norm, res_norm = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "dx_mm": 1.0,
                "skip_return_path": True,
                "coupled": False,
            },
        )
        assert status_norm == 200, f"Unexpected analyze response: {res_norm}"
        assert res_norm["ok"] is True
        assert res_norm.get("performance_mode") is None
        norm_cache_key = res_norm["cache"]["cache_key"]

        status_perf, res_perf = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "dx_mm": 1.0,
                "skip_return_path": True,
                "coupled": False,
                "performance_mode": True,
                "resource_budget_ratio": 0.75,
            },
        )
        assert status_perf == 200
        assert res_perf["ok"] is True
        assert res_perf["performance_mode"] is True
        assert res_perf["summary"]["performance_mode"] is True
        assert res_perf["performance_budget"]["ratio"] == pytest.approx(0.75)
        assert res_perf["cache"]["hit"] is False
        assert res_perf["cache"]["cache_key"] != norm_cache_key

        # 3. /api/v1/scan-rails with performance_mode=True
        status_scan, res_scan = _post_json(
            f"{base_url}/api/v1/scan-rails",
            {
                "board_token": token,
                "dx_mm": 1.0,
                "performance_mode": True,
                "resource_budget_ratio": 0.75,
            },
        )
        assert status_scan == 200
        assert res_scan["ok"] is True
        assert res_scan["performance_mode"] is True
        assert res_scan["performance_budget"]["max_rails"] is None

        # 4. 409 LARGE_PROJECT_CONFIRM_REQUIRED gate when dx_mm forces >500k grid cells
        status_409, res_409 = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "dx_mm": 0.05,
                "skip_return_path": True,
                "require_large_project_confirm": True,
            },
        )
        assert status_409 == 409
        assert res_409["ok"] is False
        assert res_409["error_code"] == "LARGE_PROJECT_CONFIRM_REQUIRED"
        assert res_409["large_project"]["is_large"] is True
        assert res_409["host_perf_profile"]["ratio"] == pytest.approx(0.75)

        # Also verify 409 on /api/v1/scan-rails
        status_scan_409, res_scan_409 = _post_json(
            f"{base_url}/api/v1/scan-rails",
            {
                "board_token": token,
                "dx_mm": 0.05,
                "require_large_project_confirm": True,
            },
        )
        assert status_scan_409 == 409
        assert res_scan_409["error_code"] == "LARGE_PROJECT_CONFIRM_REQUIRED"


@pytest.mark.integration
def test_http_bridge_defers_vcs_baseline_for_large_project_and_commits_lazily(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws_root = tmp_path / "managed_ws"
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(ws_root))
    raw_bytes = demo_board_bytes()
    orig_assess = http_bridge_mod.assess_large_project

    def _force_large_assess(*args: Any, **kwargs: Any) -> Any:
        res = orig_assess(*args, **kwargs)
        return replace(res, is_large=True, reasons_zh=("测试模拟大型多层板",))

    monkeypatch.setattr(http_bridge_mod, "assess_large_project", _force_large_assess)

    with _running_bridge(cache_dir=tmp_path / "cache") as base_url:
        status, inspected = _post_bytes(f"{base_url}/api/v1/inspect", raw_bytes, "large_sim.epro2")
        assert status == 200
        assert inspected["ok"] is True
        assert inspected["board_summary"]["large_project"]["is_large"] is True
        ws = inspected["workspace"]
        repo = HardwareRepo(ws["repo_root"])
        # Baseline commit is deferred during /api/v1/inspect for large projects
        assert repo.log(limit=1) == []

        # Accessing /api/v1/vcs/status lazily materializes the baseline commit
        st_vcs, vcs_status = _post_json(
            f"{base_url}/api/v1/vcs/status",
            {"board_token": inspected["board_token"]},
        )
        assert st_vcs == 200
        assert vcs_status["ok"] is True
        assert vcs_status["head_commit"] is not None
        assert str(vcs_status["head_commit"]["message"]).startswith("自动基线：首次读取")
        assert len(repo.log(limit=1)) == 1


# ---------------------------------------------------------------------------
# 5. Frontend assembled iframe/index.html verification
# ---------------------------------------------------------------------------


def test_assembled_iframe_contains_large_project_perf_modal_and_hooks() -> None:
    assert IFRAME_HTML.is_file(), f"Missing assembled iframe at {IFRAME_HTML}"
    html = IFRAME_HTML.read_text(encoding="utf-8")

    # Modal dialog & strict 2-button confirm/defer
    assert 'id="edsPerfConfirmDialog"' in html
    assert 'id="btnPerfDeferSolve"' in html
    assert 'id="btnPerfConfirm95"' in html
    assert 'id="perfModeStatusPill"' in html

    # PerformanceGuard module and core methods
    assert "PerformanceGuard" in html
    assert "confirmBeforeSolve" in html
    assert "assessLargeProject" in html

    # Ensure modal uses native .showModal() and carries performance_mode payload
    assert "showModal" in html
    assert "performance_mode" in html

    # Check that heavy solve entrypoints invoke PerformanceGuard.confirmBeforeSolve
    confirm_calls = re.findall(r"PerformanceGuard\.confirmBeforeSolve\s*\(", html)
    assert len(confirm_calls) >= 8, (
        "Expected at least 8 PerformanceGuard.confirmBeforeSolve call sites, "
        f"found {len(confirm_calls)}"
    )

    # Settings toggle (default off) + concise description + high-resource warning + no 95% badge
    assert 'id="cfgPerfModeEnabled"' in html
    assert 'id="cfgPerfModeEnabled" type="checkbox" checked' not in html
    assert "<span>开启性能模式</span>" in html
    assert "开启性能模式警告" in html
    assert "高 CPU 与高内存占用" in html
    assert "性能模式 95%" not in html
    assert "全力全量 95%" not in html
    assert "95%" not in html


def test_physics_analysis_js_uses_one_progressive_job_for_all_sizes() -> None:
    assert PHYSICS_ANALYSIS_JS.is_file()
    js = PHYSICS_ANALYSIS_JS.read_text(encoding="utf-8")
    assert js.count("await ProgressiveRunner.run(") == 1
    assert "endpoint: '/api/v1/analyze'" in js
    assert "skip_board_audits: true" not in js
    assert "phase1Rendered" not in js
    assert "preserveInspectState: true" in js
    assert "applyAnalysisDelta(delta, progress)" in js
    assert "BOARD_TOKEN_NOT_FOUND" in js
