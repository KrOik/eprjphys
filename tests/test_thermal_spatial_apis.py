"""Unit & integration tests for 2.5D thermal layer_z_mm serialization and spatial query APIs."""

from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace

import anyio
import numpy as np
import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.routers.board import router as board_router
from eprjphys.mcp.routers.power import router as power_router
from eprjphys.mcp.toolsets import McpAppBuilder
from eprjphys.orchestration import thermal_study
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions
from eprjphys.server.bridge.heatmaps import (
    _build_heatmaps_payload,
    _build_heatmaps_payload_from_dicts,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


def _make_linear_volume() -> dict:
    """Create a 4-layer synthetic volume where T(x, y, z) = 30 + 2*x + 0.5*y - 4*z."""
    nx, ny = 20, 16
    dx = 1.0
    ox, oy = 0.0, 0.0
    layer_names = ("TopLayer", "Inner1", "Inner2", "BottomLayer")
    layer_z_mm = (0.0, 0.5, 1.1, 1.6)
    xs = ox + (np.arange(nx, dtype=np.float64) + 0.5) * dx
    ys = oy + (np.arange(ny, dtype=np.float64) + 0.5) * dx
    xx, yy = np.meshgrid(xs, ys)
    grids = np.stack([30.0 + 2.0 * xx + 0.5 * yy - 4.0 * z for z in layer_z_mm], axis=0)
    return {
        "geometry_hash": "synthetic-4l",
        "layer_names": layer_names,
        "layer_z_mm": layer_z_mm,
        "origin_mm": (ox, oy),
        "dx_mm": dx,
        "nx": nx,
        "ny": ny,
        "temperature_c": grids,
        "board_mask": np.ones((ny, nx), dtype=bool),
        "ambient_temp_c": 25.0,
    }


def test_thermal_schemas_keep_all_layers_default_false() -> None:
    opts = ThermalSolveOptions()
    assert opts.all_layers is False
    assert opts.include_fields is False


def test_clone_trial_response_preserves_layer_z_mm() -> None:
    payload = {
        "layer_names": ["TopLayer", "Inner1", "BottomLayer"],
        "layer_z_mm": [0.0, 0.6, 1.6],
        "fields": [
            {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [40.0, 41.0]},
            {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [35.0, 36.0]},
        ],
        "nx": 2,
        "ny": 1,
        "dx_mm": 1.0,
        "origin_mm": [0.0, 0.0],
    }
    cloned = thermal_study._clone_trial_response(payload)
    assert cloned["layer_z_mm"] == [0.0, 0.6, 1.6]
    assert [f["z_mm"] for f in cloned["fields"]] == [0.0, 1.6]
    cloned["layer_z_mm"][0] = 99.0
    cloned["fields"][0]["temp_c"][0] = -1.0
    assert payload["layer_z_mm"][0] == 0.0
    assert payload["fields"][0]["temp_c"][0] == 40.0


def test_build_heatmaps_payload_includes_layer_z_mm() -> None:
    nx, ny = 4, 3
    ir_res = SimpleNamespace(
        layer_names=("TopLayer", "Inner1", "BottomLayer"),
        x_coords_mm=np.array([0.5, 1.5, 2.5, 3.5]),
        y_coords_mm=np.array([0.5, 1.5, 2.5]),
        dx_mm=1.0,
        dy_mm=1.0,
        reference_voltage_v=3.3,
        voltage_v=np.full((3, ny, nx), 3.28, dtype=np.float64),
        current_density_a_per_mm2=np.full((3, ny, nx), 1.5, dtype=np.float64),
    )
    coupled_res = SimpleNamespace(
        thermal_result=SimpleNamespace(
            layer_names=("TopLayer", "Inner1", "BottomLayer"),
            layer_z_mm=(0.0, 0.55, 1.6),
            temperature_c=np.full((3, ny, nx), 45.0, dtype=np.float64),
        )
    )
    heatmaps = _build_heatmaps_payload(ir_res, coupled_res, coupled_requested=True)
    assert [hm["layer_z_mm"] for hm in heatmaps] == [0.0, 0.55, 1.6]

    heatmaps_no_thermal = _build_heatmaps_payload(ir_res, None, coupled_requested=False)
    assert [hm["layer_z_mm"] for hm in heatmaps_no_thermal] == [None, None, None]

    ir_dict = {
        "layer_names": ["TopLayer", "BottomLayer"],
        "x_coords_mm": [0.5, 1.5],
        "y_coords_mm": [0.5, 1.5],
        "dx_mm": 1.0,
        "dy_mm": 1.0,
        "reference_voltage_v": 5.0,
        "voltage_v": np.full((2, 2, 2), 4.95).tolist(),
        "current_density_a_per_mm2": np.full((2, 2, 2), 2.0).tolist(),
    }
    thermal_dict = {
        "layer_names": ["TopLayer", "BottomLayer"],
        "layer_z_mm": [0.0, 1.57],
        "temperature_c": np.full((2, 2, 2), 52.0).tolist(),
    }
    hm_dicts = _build_heatmaps_payload_from_dicts(ir_dict, thermal_dict, coupled_requested=True)
    assert [hm["layer_z_mm"] for hm in hm_dicts] == [0.0, 1.57]


def test_spatial_bilinear_accuracy_oob_and_payload_budget() -> None:
    vol = _make_linear_volume()

    # Exact bilinear interpolation on a linear field at a non-grid-center point
    x_q, y_q = 7.25, 4.75
    probe = thermal_study.thermal_probe_point(vol, x_q, y_q)
    assert probe["in_bounds"] is True
    assert len(probe["layers"]) == 4
    for layer_entry, z in zip(probe["layers"], vol["layer_z_mm"], strict=True):
        expected = round(30.0 + 2.0 * x_q + 0.5 * y_q - 4.0 * z, 2)
        assert layer_entry["z_mm"] == pytest.approx(z, abs=1e-4)
        assert layer_entry["temp_c"] == pytest.approx(expected, abs=0.02)
    assert probe["delta_z_c"] == pytest.approx(4.0 * 1.6, abs=0.02)
    assert probe["grad_z_c_per_mm"] == pytest.approx(4.0, abs=0.02)
    assert len(json.dumps(probe).encode("utf-8")) < 2048

    # Out-of-bounds point returns null temperatures cleanly
    oob = thermal_study.thermal_probe_point(vol, -5.0, 100.0)
    assert oob["in_bounds"] is False
    assert all(entry["temp_c"] is None for entry in oob["layers"])
    assert oob["top_temp_c"] is None
    assert oob["delta_z_c"] is None

    # 1D line profile across board and partially out of bounds
    prof = thermal_study.thermal_line_profile(vol, 2.0, 3.0, 12.0, 3.0, layer="Inner1", n_samples=21)
    assert prof["layer"] == "Inner1"
    assert prof["z_mm"] == pytest.approx(0.5, abs=1e-4)
    assert len(prof["s_mm"]) == 21
    assert len(prof["temp_c"]) == 21
    # Midpoint is (7.0, 3.0), z=0.5 -> 30 + 14 + 1.5 - 2 = 43.5
    assert prof["temp_c"][10] == pytest.approx(43.5, abs=0.02)
    assert len(json.dumps(prof).encode("utf-8")) < 2048

    prof_oob = thermal_study.thermal_line_profile(vol, -2.0, 3.0, 4.0, 3.0, n_samples=7)
    assert prof_oob["temp_c"][0] is None
    assert prof_oob["temp_c"][-1] is not None

    # 2D cross section across all 4 layers
    cs = thermal_study.thermal_cross_section(vol, 2.0, 2.0, 12.0, 10.0, n_samples=25)
    assert len(cs["s_mm"]) == 25
    assert len(cs["layers"]) == 4
    assert [row["z_mm"] for row in cs["layers"]] == [0.0, 0.5, 1.1, 1.6]
    assert len(json.dumps(cs).encode("utf-8")) < 2048

    # n_samples bounds enforcement
    with pytest.raises(ValueError, match="n_samples"):
        thermal_study.thermal_line_profile(vol, 1.0, 1.0, 5.0, 5.0, n_samples=1)
    with pytest.raises(ValueError, match="n_samples"):
        thermal_study.thermal_cross_section(vol, 1.0, 1.0, 5.0, 5.0, n_samples=513)


def test_resolve_cached_thermal_volume_from_trial_cache() -> None:
    thermal_study.clear_thermal_study_cache()
    try:
        trial_payload = {
            "geometry_hash": "direct-cache-hash",
            "layer_names": ["TopLayer", "BottomLayer"],
            "layer_z_mm": [0.0, 1.6],
            "nx": 2,
            "ny": 2,
            "dx_mm": 1.0,
            "origin_mm": [0.0, 0.0],
            "fields": [
                {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [50.0, 52.0, 54.0, 56.0]},
                {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [42.0, 44.0, 46.0, 48.0]},
            ],
        }
        with thermal_study._THERMAL_CACHE_LOCK:
            thermal_study._THERMAL_TRIAL_CACHE["k1"] = trial_payload
        vol = thermal_study.resolve_cached_thermal_volume("direct-cache-hash")
        assert vol is not None
        probe = thermal_study.thermal_probe_point(vol, 1.0, 1.0)
        assert probe["in_bounds"] is True
        assert probe["layers"][0]["temp_c"] == pytest.approx(53.0, abs=0.02)
        assert probe["layers"][1]["temp_c"] == pytest.approx(45.0, abs=0.02)
    finally:
        thermal_study.clear_thermal_study_cache()


@pytest.mark.integration
def test_thermal_trial_and_mcp_spatial_tools_end_to_end() -> None:
    """Verify _thermal_trial layer_z_mm and MCP probe_point / line_profile / cross_section."""
    thermal_study.clear_thermal_study_cache()

    async def _run() -> None:
        from mcp import ClientSession
        from mcp.shared.memory import create_client_server_memory_streams

        runtime = McpRuntimeContext()
        server = McpAppBuilder().include_routers([board_router, power_router]).build(runtime)

        async with create_client_server_memory_streams() as (client_streams, server_streams):
            client_read, client_write = client_streams
            server_read, server_write = server_streams
            init_opts = server.create_initialization_options()

            async with anyio.create_task_group() as tg:
                tg.start_soon(server.run, server_read, server_write, init_opts, True)
                try:
                    async with ClientSession(client_read, client_write) as session:
                        await session.initialize()
                        solve_res = await session.call_tool(
                            "eprjphys_power_thermal_solve",
                            {
                                "board_path": str(DEMO_BOARD),
                                "dx_mm": 1.0,
                                "all_layers": False,
                                "include_fields": False,
                            },
                        )
                        solve_data = solve_res.structured_content
                        assert solve_data["ok"] is True
                        assert isinstance(solve_data["layer_z_mm"], list)
                        assert len(solve_data["layer_z_mm"]) >= 2
                        assert solve_data["layer_z_mm"][0] >= 0.0
                        assert solve_data["layer_z_mm"][-1] > solve_data["layer_z_mm"][0]
                        assert all(
                            a < b
                            for a, b in zip(
                                solve_data["layer_z_mm"], solve_data["layer_z_mm"][1:], strict=False
                            )
                        )
                        # include_fields=False omits 2D grids while retaining spatial metadata
                        assert "fields" not in solve_data

                        ox, oy = solve_data["origin_mm"]
                        dx = solve_data["dx_mm"]
                        cx = ox + 0.5 * solve_data["nx"] * dx
                        cy = oy + 0.5 * solve_data["ny"] * dx

                        probe_res = await session.call_tool(
                            "eprjphys_power_probe_point",
                            {"board_path": str(DEMO_BOARD), "x_mm": cx, "y_mm": cy},
                        )
                        probe_data = probe_res.structured_content
                        assert probe_data["ok"] is True
                        assert probe_data["in_bounds"] is True
                        assert len(probe_data["layers"]) == len(solve_data["layer_z_mm"])
                        assert len(json.dumps(probe_data).encode("utf-8")) < 2048

                        # Out of bounds probe returns null temperatures cleanly
                        oob_res = await session.call_tool(
                            "eprjphys_power_probe_point",
                            {"board_path": str(DEMO_BOARD), "x_mm": ox - 50.0, "y_mm": oy - 50.0},
                        )
                        oob_data = oob_res.structured_content
                        assert oob_data["ok"] is True
                        assert oob_data["in_bounds"] is False
                        assert all(entry["temp_c"] is None for entry in oob_data["layers"])

                        line_res = await session.call_tool(
                            "eprjphys_power_line_profile",
                            {
                                "board_path": str(DEMO_BOARD),
                                "x0_mm": ox + 1.0,
                                "y0_mm": cy,
                                "x1_mm": ox + solve_data["nx"] * dx - 1.0,
                                "y1_mm": cy,
                                "n_samples": 16,
                            },
                        )
                        line_data = line_res.structured_content
                        assert line_data["ok"] is True
                        assert len(line_data["temp_c"]) == 16
                        assert len(json.dumps(line_data).encode("utf-8")) < 2048

                        cs_res = await session.call_tool(
                            "eprjphys_power_cross_section",
                            {
                                "board_path": str(DEMO_BOARD),
                                "x0_mm": ox + 1.0,
                                "y0_mm": cy,
                                "x1_mm": ox + solve_data["nx"] * dx - 1.0,
                                "y1_mm": cy,
                                "n_samples": 16,
                            },
                        )
                        cs_data = cs_res.structured_content
                        assert cs_data["ok"] is True
                        assert len(cs_data["layers"]) == len(solve_data["layer_z_mm"])
                        assert len(cs_data["s_mm"]) == 16
                        assert len(json.dumps(cs_data).encode("utf-8")) < 2048
                finally:
                    tg.cancel_scope.cancel()

    anyio.run(_run)


@pytest.mark.integration
def test_http_bridge_spatial_routes() -> None:
    """Verify /api/v1/board/thermal/{probe_point,line_profile,cross_section} HTTP bridge routes."""
    import threading
    from urllib.request import Request, urlopen

    from eprjphys.server.bridge.server import BridgeServer

    thermal_study.clear_thermal_study_cache()
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def _post(path: str, payload: dict) -> dict:
        req = Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-EprjPhys-Client-Id": "test-spatial"},
            method="POST",
        )
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        import base64

        b64 = base64.b64encode(DEMO_BOARD.read_bytes()).decode("ascii")
        inspected = _post(
            "/api/v1/inspect",
            {"filename": DEMO_BOARD.name, "content_base64": b64},
        )
        token = inspected["board_token"]

        solved = _post(
            "/api/v1/board/thermal",
            {"board_token": token, "dx_mm": 1.0},
        )
        assert solved["ok"] is True
        assert isinstance(solved["layer_z_mm"], list)
        assert len(solved["layer_z_mm"]) >= 2

        ox, oy = solved["origin_mm"]
        dx = solved["dx_mm"]
        cx = ox + 0.5 * solved["nx"] * dx
        cy = oy + 0.5 * solved["ny"] * dx

        probe = _post(
            "/api/v1/board/thermal/probe_point",
            {"board_token": token, "x_mm": cx, "y_mm": cy},
        )
        assert probe["ok"] is True
        assert probe["in_bounds"] is True
        assert len(probe["layers"]) == len(solved["layer_z_mm"])
        assert len(json.dumps(probe).encode("utf-8")) < 2048

        line = _post(
            "/api/v1/board/thermal/line_profile",
            {
                "board_token": token,
                "x0_mm": ox + 1.0,
                "y0_mm": cy,
                "x1_mm": ox + solved["nx"] * dx - 1.0,
                "y1_mm": cy,
                "n_samples": 16,
            },
        )
        assert line["ok"] is True
        assert len(line["temp_c"]) == 16

        cs = _post(
            "/api/v1/board/thermal/cross_section",
            {
                "board_token": token,
                "x0_mm": ox + 1.0,
                "y0_mm": cy,
                "x1_mm": ox + solved["nx"] * dx - 1.0,
                "y1_mm": cy,
                "n_samples": 16,
            },
        )
        assert cs["ok"] is True
        assert len(cs["layers"]) == len(solved["layer_z_mm"])
        assert len(cs["s_mm"]) == 16
    finally:
        server.shutdown()
        server.server_close()
        thermal_study.clear_thermal_study_cache()


def test_resolve_cached_thermal_volume_rejects_empty_and_wildcard_entries() -> None:
    thermal_study.clear_thermal_study_cache()
    try:
        spatial_vol = _make_linear_volume()
        thermal_study._store_spatial_volume(
            "scen-board-a",
            geometry_hash="board-a-hash",
            layer_names=spatial_vol["layer_names"],
            layer_z_mm=spatial_vol["layer_z_mm"],
            origin_mm=spatial_vol["origin_mm"],
            dx_mm=spatial_vol["dx_mm"],
            nx=spatial_vol["nx"],
            ny=spatial_vol["ny"],
            temperature_c=spatial_vol["temperature_c"],
            board_mask=spatial_vol["board_mask"],
            ambient_temp_c=spatial_vol["ambient_temp_c"],
        )
        # Empty scenario key must not populate a "__latest__" fallback entry.
        thermal_study._store_spatial_volume(
            "",
            geometry_hash="board-empty",
            layer_names=spatial_vol["layer_names"],
            layer_z_mm=spatial_vol["layer_z_mm"],
            origin_mm=spatial_vol["origin_mm"],
            dx_mm=spatial_vol["dx_mm"],
            nx=spatial_vol["nx"],
            ny=spatial_vol["ny"],
            temperature_c=spatial_vol["temperature_c"],
            board_mask=spatial_vol["board_mask"],
            ambient_temp_c=spatial_vol["ambient_temp_c"],
        )
        assert "__latest__" not in thermal_study._THERMAL_SPATIAL_CACHE

        poison_no_geom = {
            "layer_names": ["TopLayer", "BottomLayer"],
            "layer_z_mm": [0.0, 1.6],
            "nx": 2,
            "ny": 2,
            "dx_mm": 1.0,
            "origin_mm": [0.0, 0.0],
            "fields": [
                {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [99.0, 99.0, 99.0, 99.0]},
                {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [99.0, 99.0, 99.0, 99.0]},
            ],
        }
        trial_with_scenario = {
            **poison_no_geom,
            "geometry_hash": "board-a-hash",
            "scenario_key": "scen-board-a",
            "fields": [
                {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [41.0, 41.0, 41.0, 41.0]},
                {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [39.0, 39.0, 39.0, 39.0]},
            ],
        }
        trial_missing_scenario = {
            **poison_no_geom,
            "geometry_hash": "board-a-hash",
            "fields": [
                {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [88.0, 88.0, 88.0, 88.0]},
                {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [88.0, 88.0, 88.0, 88.0]},
            ],
        }
        with thermal_study._THERMAL_CACHE_LOCK:
            thermal_study._THERMAL_TRIAL_CACHE["t_scen"] = trial_with_scenario
            thermal_study._THERMAL_TRIAL_CACHE["t_no_scen"] = trial_missing_scenario
            thermal_study._THERMAL_TRIAL_CACHE["t_poison"] = poison_no_geom

        # Empty / None keys never return the latest cached entry.
        assert thermal_study.resolve_cached_thermal_volume() is None
        assert thermal_study.resolve_cached_thermal_volume(None) is None
        assert thermal_study.resolve_cached_thermal_volume("") is None
        assert thermal_study.resolve_cached_thermal_volume("board-a-hash", scenario_key="") is None

        # Unrelated board never matches poison entry missing geometry_hash.
        assert thermal_study.resolve_cached_thermal_volume("board-b-hash") is None
        assert (
            thermal_study.resolve_cached_thermal_volume("board-b-hash", scenario_key="scen-board-b")
            is None
        )

        # Different scenario on same board never hits another scenario or missing-scenario trial.
        assert (
            thermal_study.resolve_cached_thermal_volume("board-a-hash", scenario_key="scen-other")
            is None
        )
        # Exact scenario match hits spatial cache.
        hit = thermal_study.resolve_cached_thermal_volume("board-a-hash", scenario_key="scen-board-a")
        assert hit is not None
        assert hit["scenario_key"] == "scen-board-a"
        assert hit["geometry_hash"] == "board-a-hash"

        # Evict spatial cache and verify strict trial-cache fallback matching.
        with thermal_study._THERMAL_CACHE_LOCK:
            thermal_study._THERMAL_SPATIAL_CACHE.clear()
        trial_hit = thermal_study.resolve_cached_thermal_volume(
            "board-a-hash", scenario_key="scen-board-a"
        )
        assert trial_hit is not None
        assert trial_hit["scenario_key"] == "scen-board-a"
        assert float(trial_hit["temperature_c"][0, 0, 0]) == pytest.approx(41.0)
        assert (
            thermal_study.resolve_cached_thermal_volume("board-a-hash", scenario_key="scen-other")
            is None
        )
        assert thermal_study.resolve_cached_thermal_volume("board-b-hash") is None
    finally:
        thermal_study.clear_thermal_study_cache()


def test_spatial_tools_isolate_intents_and_reuse_cached_volume(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eprjphys.services import power_service

    thermal_study.clear_thermal_study_cache()
    nominal_intent = tmp_path / "nominal.yaml"
    nominal_intent.write_text(
        "schema_version: '0.1'\nambient_temp_c: 25.0\n",
        encoding="utf-8",
    )
    high_ambient_intent = tmp_path / "high_ambient.yaml"
    high_ambient_intent.write_text(
        "schema_version: '0.1'\nambient_temp_c: 65.0\n",
        encoding="utf-8",
    )

    solve_calls = 0
    real_solve = power_service.run_power_thermal_solve

    def _counting_solve(*args, **kwargs):
        nonlocal solve_calls
        solve_calls += 1
        return real_solve(*args, **kwargs)

    monkeypatch.setattr(power_service, "run_power_thermal_solve", _counting_solve)

    try:
        # First call with nominal intent auto-solves once.
        probe_nom = power_service.run_power_probe_point(
            DEMO_BOARD, x_mm=20.0, y_mm=15.0, intent_path=nominal_intent
        )
        assert solve_calls == 1
        assert probe_nom["in_bounds"] is True
        nom_temp = probe_nom["top_temp_c"]
        assert nom_temp is not None

        # Subsequent line_profile and cross_section with same board + intent hit spatial cache.
        line_nom = power_service.run_power_line_profile(
            DEMO_BOARD,
            x0_mm=5.0,
            y0_mm=15.0,
            x1_mm=35.0,
            y1_mm=15.0,
            n_samples=8,
            intent_path=nominal_intent,
        )
        cs_nom = power_service.run_power_cross_section(
            DEMO_BOARD,
            x0_mm=5.0,
            y0_mm=15.0,
            x1_mm=35.0,
            y1_mm=15.0,
            n_samples=8,
            intent_path=nominal_intent,
        )
        assert solve_calls == 1

        # Switching to a different intent on the same board must miss and re-solve.
        probe_high = power_service.run_power_probe_point(
            DEMO_BOARD, x_mm=20.0, y_mm=15.0, intent_path=high_ambient_intent
        )
        assert solve_calls == 2
        assert probe_high["in_bounds"] is True
        high_temp = probe_high["top_temp_c"]
        assert high_temp is not None
        assert high_temp > nom_temp + 30.0

        # Line profile and cross section for high_ambient_intent hit the new cache entry.
        line_high = power_service.run_power_line_profile(
            DEMO_BOARD,
            x0_mm=5.0,
            y0_mm=15.0,
            x1_mm=35.0,
            y1_mm=15.0,
            n_samples=8,
            intent_path=high_ambient_intent,
        )
        cs_high = power_service.run_power_cross_section(
            DEMO_BOARD,
            x0_mm=5.0,
            y0_mm=15.0,
            x1_mm=35.0,
            y1_mm=15.0,
            n_samples=8,
            intent_path=high_ambient_intent,
        )
        assert solve_calls == 2
        assert line_high["max_temp_c"] > line_nom["max_temp_c"] + 30.0
        assert cs_high["max_temp_c"] > cs_nom["max_temp_c"] + 30.0

        # Switching back to nominal intent hits its cached volume without re-solving.
        probe_nom_again = power_service.run_power_probe_point(
            DEMO_BOARD, x_mm=20.0, y_mm=15.0, intent_path=nominal_intent
        )
        assert solve_calls == 2
        assert probe_nom_again["top_temp_c"] == pytest.approx(nom_temp, abs=1e-4)
    finally:
        thermal_study.clear_thermal_study_cache()


@pytest.mark.integration
def test_http_bridge_rejects_poisoned_trial_cache_and_tracks_active_scenario() -> None:
    import base64
    import threading
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from eprjphys.server.bridge.server import BridgeServer

    thermal_study.clear_thermal_study_cache()
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post(path: str, payload: dict) -> tuple[int, dict]:
        req = Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-EprjPhys-Client-Id": "test-spatial-iso"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        b64 = base64.b64encode(DEMO_BOARD.read_bytes()).decode("ascii")
        status, inspected = _post(
            "/api/v1/inspect",
            {"filename": DEMO_BOARD.name, "content_base64": b64},
        )
        assert status == 200
        token = inspected["board_token"]

        # Inject a poisoned trial cache entry with no geometry_hash.
        with thermal_study._THERMAL_CACHE_LOCK:
            thermal_study._THERMAL_TRIAL_CACHE["poison-no-geom"] = {
                "layer_names": ["TopLayer", "BottomLayer"],
                "layer_z_mm": [0.0, 1.6],
                "nx": 2,
                "ny": 2,
                "dx_mm": 100.0,
                "origin_mm": [-50.0, -50.0],
                "fields": [
                    {"layer": "TopLayer", "z_mm": 0.0, "temp_c": [99.0, 99.0, 99.0, 99.0]},
                    {"layer": "BottomLayer", "z_mm": 1.6, "temp_c": [99.0, 99.0, 99.0, 99.0]},
                ],
            }

        status, miss = _post(
            "/api/v1/board/thermal/probe_point",
            {"board_token": token, "x_mm": 20.0, "y_mm": 15.0},
        )
        assert status == 400
        assert miss.get("error_code") == "THERMAL_CACHE_MISS"

        # Solve at ambient 25 C and probe.
        status, solved_25 = _post(
            "/api/v1/board/thermal",
            {"board_token": token, "dx_mm": 1.0, "ambient_temp_c": 25.0},
        )
        assert status == 200
        assert solved_25["ok"] is True
        ox, oy = solved_25["origin_mm"]
        dx = solved_25["dx_mm"]
        cx = ox + 0.5 * solved_25["nx"] * dx
        cy = oy + 0.5 * solved_25["ny"] * dx

        status, probe_25 = _post(
            "/api/v1/board/thermal/probe_point",
            {"board_token": token, "x_mm": cx, "y_mm": cy},
        )
        assert status == 200
        assert probe_25["ok"] is True
        t_25 = probe_25["top_temp_c"]

        # Solve the same board at ambient 65 C and verify probe tracks the new active scenario.
        status, solved_65 = _post(
            "/api/v1/board/thermal",
            {"board_token": token, "dx_mm": 1.0, "ambient_temp_c": 65.0},
        )
        assert status == 200
        assert solved_65["ok"] is True
        assert solved_65["scenario_key"] != solved_25["scenario_key"]

        status, probe_65 = _post(
            "/api/v1/board/thermal/probe_point",
            {"board_token": token, "x_mm": cx, "y_mm": cy},
        )
        assert status == 200
        assert probe_65["ok"] is True
        assert probe_65["top_temp_c"] > t_25 + 30.0
    finally:
        server.shutdown()
        server.server_close()
        thermal_study.clear_thermal_study_cache()
