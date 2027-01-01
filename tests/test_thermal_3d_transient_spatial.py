"""Tests for 3D solid, transient, and trial-isolated thermal spatial query APIs."""

from __future__ import annotations

import json
import pathlib
from contextlib import nullcontext
from types import SimpleNamespace

import anyio
import numpy as np
import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.routers.board import router as board_router
from eprjphys.mcp.routers.power import router as power_router
from eprjphys.mcp.toolsets import McpAppBuilder
from eprjphys.orchestration import thermal_study
from eprjphys.server.bridge.handlers_board import BoardController, BridgeValidationError
from eprjphys.services import power_service
from eprjphys.solvers.thermal_3d_mesh_voxel import Solid3DThermalResult

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


class _DummyBridgeHandler(BoardController):
    """Minimal harness to exercise BoardController thermal spatial handlers directly."""

    def __init__(self, geometry_hash: str, board_token: str = "tok-test") -> None:
        self._entry = SimpleNamespace(
            board_token=board_token,
            geometry_hash=geometry_hash,
            board=object(),
            intent=None,
        )

    def _decode_json_object(self, body):
        if isinstance(body, (bytes, bytearray)):
            return json.loads(body.decode("utf-8"))
        return dict(body)

    def _require_cached_entry(self, token_raw=None, *, field_name: str = "board_token"):
        return self._entry

    def _maybe_enforce_session_routing(self, data):
        return nullcontext()


def _make_3d_transient_volume() -> dict:
    """Build a synthetic 2-layer PCB + 3D heatsink solid + 3 transient snapshots."""
    nx, ny = 10, 8
    dx = 2.0
    ox, oy = 0.0, 0.0
    layer_names = ("TopLayer", "BottomLayer")
    layer_z_mm = (0.0, 1.6)
    xs = ox + (np.arange(nx, dtype=np.float32) + 0.5) * dx
    ys = oy + (np.arange(ny, dtype=np.float32) + 0.5) * dx
    xx, yy = np.meshgrid(xs, ys)

    # Steady/final frame (t = 10.0s): T_top = 40 + x, T_bot = 32 + x
    t_final = np.stack([40.0 + xx, 32.0 + xx], axis=0).astype(np.float32)

    # Board mask with a cutout hole at ix in [4, 5], iy in [3, 4]
    board_mask = np.ones((ny, nx), dtype=bool)
    board_mask[3:5, 4:6] = False

    # 3D heatsink solid above the board (z in [2.0, 6.0], x in [4.0, 12.0], y in [4.0, 10.0])
    # Two voxels stacked in Z: lower voxel centered at z=3.0 (65°C), upper voxel at z=5.0 (55°C)
    solid_centers = np.array(
        [
            [8.0, 7.0, 3.0],
            [8.0, 7.0, 5.0],
        ],
        dtype=np.float32,
    )
    solid_sizes = np.array(
        [
            [8.0, 6.0, 2.0],
            [8.0, 6.0, 2.0],
        ],
        dtype=np.float32,
    )
    solid_final = {
        "solid_id": "HS1",
        "name": "Heatsink_U1",
        "refdes": "U1",
        "centers_mm": solid_centers,
        "cell_sizes_mm": solid_sizes,
        "temperatures_c": np.array([65.0, 55.0], dtype=np.float32),
        "aabb_min_mm": np.array([4.0, 4.0, 2.0], dtype=np.float32),
        "aabb_max_mm": np.array([12.0, 10.0, 6.0], dtype=np.float32),
        "peak_temp_c": 65.0,
        "mean_temp_c": 60.0,
        "min_temp_c": 55.0,
    }

    # Transient snapshots:
    # idx 0: t=0.0s (ambient 25°C)
    # idx 1: t=2.0s (mid-pulse peak! +50°C hotter than final)
    # idx 2: t=10.0s (cooled down to final)
    t_snap0 = np.full((2, ny, nx), 25.0, dtype=np.float32)
    t_snap1 = (t_final + 50.0).astype(np.float32)
    t_snap2 = t_final.copy()

    solid_snap0 = {
        **solid_final,
        "temperatures_c": np.array([25.0, 25.0], dtype=np.float32),
        "peak_temp_c": 25.0,
        "mean_temp_c": 25.0,
        "min_temp_c": 25.0,
    }
    solid_snap1 = {
        **solid_final,
        "temperatures_c": np.array([115.0, 95.0], dtype=np.float32),
        "peak_temp_c": 115.0,
        "mean_temp_c": 105.0,
        "min_temp_c": 95.0,
    }
    solid_snap2 = {**solid_final}

    return {
        "geometry_hash": "geom-3d-tr",
        "volume_key": "vol-3d-tr-001",
        "layer_names": layer_names,
        "layer_z_mm": layer_z_mm,
        "origin_mm": (ox, oy),
        "dx_mm": dx,
        "nx": nx,
        "ny": ny,
        "temperature_c": t_final,
        "board_mask": board_mask,
        "ambient_temp_c": 25.0,
        "solids": [solid_final],
        "snapshots": [
            {"time_s": 0.0, "temperature_c": t_snap0, "solids": [solid_snap0]},
            {"time_s": 2.0, "temperature_c": t_snap1, "solids": [solid_snap1]},
            {"time_s": 10.0, "temperature_c": t_snap2, "solids": [solid_snap2]},
        ],
    }


def test_3d_solid_and_interlayer_z_sampling_and_cutout_mask() -> None:
    vol = _make_3d_transient_volume()

    # 1. Cutout hole returns in_bounds=False / null temperatures for PCB layers
    # ix=4 -> x=9.0, iy=3 -> y=7.0 is masked out of board_mask
    cutout_probe = thermal_study.thermal_probe_point(vol, 9.0, 7.0)
    assert cutout_probe["in_bounds"] is False
    assert all(row["temp_c"] is None for row in cutout_probe["layers"])

    # 2. Same (x, y) at z=3.0mm hits the 3D heatsink solid voxel above the board!
    solid_probe = thermal_study.thermal_probe_point(vol, 9.0, 7.0, z_mm=3.0)
    assert solid_probe["in_bounds"] is True
    assert solid_probe["z_mm"] == pytest.approx(3.0, abs=1e-4)
    assert solid_probe["temp_c"] == pytest.approx(65.0, abs=0.05)
    assert solid_probe["sample_source"] == "solid_3d"
    assert solid_probe["solid"]["solid_id"] == "HS1"
    assert solid_probe["solid"]["solid_name"] == "Heatsink_U1"

    # Upper voxel at z=5.0mm
    solid_probe_hi = thermal_study.thermal_probe_point(vol, 9.0, 7.0, z_mm=5.0)
    assert solid_probe_hi["temp_c"] == pytest.approx(55.0, abs=0.05)
    assert solid_probe_hi["sample_source"] == "solid_3d"

    # 3. Interlayer Z sampling at z=0.8mm (halfway between TopLayer z=0.0 and BottomLayer z=1.6)
    # At (3.0, 3.0): TopLayer = 43.0, BottomLayer = 35.0 -> midpoint = 39.0
    mid_probe = thermal_study.thermal_probe_point(vol, 3.0, 3.0, z_mm=0.8)
    assert mid_probe["in_bounds"] is True
    assert mid_probe["sample_source"] == "pcb_interlayer"
    assert mid_probe["temp_c"] == pytest.approx(39.0, abs=0.05)
    assert mid_probe["z_interpolation"]["lower_layer"] == "TopLayer"
    assert mid_probe["z_interpolation"]["upper_layer"] == "BottomLayer"
    assert mid_probe["z_interpolation"]["weight"] == pytest.approx(0.5, abs=1e-4)

    # 4. Line profile at z_mm=3.0mm traverses air -> HS1 solid -> air
    prof_3d = thermal_study.thermal_line_profile(vol, 1.0, 7.0, 17.0, 7.0, z_mm=3.0, n_samples=9)
    assert prof_3d["z_mm"] == pytest.approx(3.0, abs=1e-4)
    # x=1.0 (idx 0) and x=17.0 (idx 8) are outside HS1 x=[4, 12] -> None
    assert prof_3d["temp_c"][0] is None
    assert prof_3d["temp_c"][-1] is None
    # x=9.0 (idx 4) is inside HS1 -> 65.0°C
    assert prof_3d["temp_c"][4] == pytest.approx(65.0, abs=0.05)
    assert prof_3d["sample_sources"][4] == "solid_3d"
    assert "HS1" in prof_3d["solid_ids"]

    # 5. Cross-section includes both PCB layers and intersected 3D solid bands
    cs = thermal_study.thermal_cross_section(vol, 1.0, 7.0, 17.0, 7.0, n_samples=9)
    assert len(cs["layers"]) == 2
    assert "solids" in cs and len(cs["solids"]) == 1
    assert cs["solids"][0]["solid_id"] == "HS1"
    assert len(cs["solids"][0]["rows"]) == 2
    z_slice_map = {round(s["z_mm"], 1): s["temp_c"] for s in cs["solids"][0]["rows"]}
    assert z_slice_map[3.0][4] == pytest.approx(65.0, abs=0.05)
    assert z_slice_map[5.0][4] == pytest.approx(55.0, abs=0.05)


def test_transient_snapshot_index_and_time_interpolation() -> None:
    vol = _make_3d_transient_volume()

    # Exact snapshot_index=1 (mid-pulse peak at t=2.0s)
    peak_probe = thermal_study.thermal_probe_point(vol, 3.0, 3.0, snapshot_index=1)
    assert peak_probe["time_s"] == pytest.approx(2.0, abs=1e-5)
    assert peak_probe["snapshot_index"] == 1
    # Final TopLayer at (3,3) was 43.0; mid-pulse peak is +50.0 -> 93.0
    assert peak_probe["layers"][0]["temp_c"] == pytest.approx(93.0, abs=0.05)

    # Solid voxel at mid-pulse peak (snapshot_index=1, z=3.0mm -> 115.0°C)
    peak_solid = thermal_study.thermal_probe_point(vol, 8.0, 7.0, z_mm=3.0, snapshot_index=1)
    assert peak_solid["temp_c"] == pytest.approx(115.0, abs=0.05)
    assert peak_solid["time_s"] == pytest.approx(2.0, abs=1e-5)

    # Interpolated time_s=1.0s (halfway between t=0.0s [25°C] and t=2.0s [93°C] -> 59.0°C)
    interp_probe = thermal_study.thermal_probe_point(vol, 3.0, 3.0, time_s=1.0)
    assert interp_probe["time_s"] == pytest.approx(1.0, abs=1e-5)
    assert interp_probe["time_interpolation"] == "linear"
    assert interp_probe["snapshot_times_s"] == [0.0, 2.0]
    assert interp_probe["interpolation_weight"] == pytest.approx(0.5, abs=1e-4)
    assert interp_probe["layers"][0]["temp_c"] == pytest.approx(59.0, abs=0.05)

    # Interpolated solid voxel at time_s=1.0s (halfway between 25°C and 115°C -> 70.0°C)
    interp_solid = thermal_study.thermal_probe_point(vol, 8.0, 7.0, z_mm=3.0, time_s=1.0)
    assert interp_solid["temp_c"] == pytest.approx(70.0, abs=0.05)

    # Out-of-range snapshot_index raises ValueError
    with pytest.raises(ValueError, match="snapshot_index"):
        thermal_study.thermal_probe_point(vol, 3.0, 3.0, snapshot_index=99)


def test_solid3d_result_extraction_and_float32_cache_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    thermal_study.clear_thermal_study_cache()
    try:
        solid_res = Solid3DThermalResult(
            name="U2",
            node_ids=np.array([0, 1], dtype=np.int32),
            refdes="U2",
            solid_names=("ENCL1",),
            voxel_count=2,
            peak_temp_c=64.0,
            mean_temp_c=60.0,
            min_temp_c=56.0,
            total_volume_m3=2.0e-9,
            heat_capacity_j_per_k=1.0e-3,
            die_peak_temp_c=64.0,
            pcb_contact_temp_c=52.0,
            pcb_contact_area_mm2=2.0,
            exterior_area_mm2=10.0,
            heat_to_board_w=1.5,
            heat_to_ambient_w=1.5,
            centers_mm=np.array([[2.0, 2.0, 3.0], [3.0, 2.0, 3.0]], dtype=np.float64),
            cell_sizes_mm=np.array([[1.0, 1.0, 1.0], [1.0, 1.0, 1.0]], dtype=np.float64),
            temperatures_c=np.array([64.0, 56.0], dtype=np.float64),
        )
        fake_res = SimpleNamespace(
            layer_names=("TopLayer", "BottomLayer"),
            layer_z_mm=(0.0, 1.6),
            origin_mm=(0.0, 0.0),
            dx_mm=1.0,
            temperature_c=np.full((2, 4, 4), 40.0, dtype=np.float64),
            board_mask=np.ones((4, 4), dtype=bool),
            ambient_temp_c=25.0,
            solid_3d_results=[solid_res],
        )

        solids = thermal_study._extract_solid_volumes(fake_res)
        thermal_study._store_spatial_volume(
            "vk-1",
            geometry_hash="geom-A",
            layer_names=("TopLayer", "BottomLayer"),
            layer_z_mm=(0.0, 1.6),
            origin_mm=(0.0, 0.0),
            dx_mm=1.0,
            nx=4,
            ny=4,
            temperature_c=fake_res.temperature_c,
            board_mask=fake_res.board_mask,
            ambient_temp_c=25.0,
            solids=solids,
        )
        vol = thermal_study.resolve_cached_thermal_volume("geom-A", volume_key="vk-1")
        assert vol is not None
        assert vol["temperature_c"].dtype == np.float32
        assert len(vol["solids"]) == 1
        assert vol["solids"][0]["temperatures_c"].dtype == np.float32
        assert vol["solids"][0]["centers_mm"].dtype == np.float32

        # Enforce tight byte ceiling to verify LRU eviction
        monkeypatch.setattr(thermal_study, "_MAX_SPATIAL_CACHE_BYTES", 512)
        for vk in ("vk-2", "vk-3"):
            thermal_study._store_spatial_volume(
                vk,
                geometry_hash="geom-A",
                layer_names=("TopLayer", "BottomLayer"),
                layer_z_mm=(0.0, 1.6),
                origin_mm=(0.0, 0.0),
                dx_mm=1.0,
                nx=4,
                ny=4,
                temperature_c=fake_res.temperature_c,
                board_mask=fake_res.board_mask,
                ambient_temp_c=25.0,
                solids=solids,
            )
        # Latest key must remain, oldest evicted when exceeding byte ceiling
        assert thermal_study.resolve_cached_thermal_volume(volume_key="vk-3") is not None
        assert thermal_study.resolve_cached_thermal_volume(volume_key="vk-1") is None
    finally:
        thermal_study.clear_thermal_study_cache()


def test_trial_volume_key_isolation_and_unknown_key_errors() -> None:
    """Two solves on the same board with different ambient/power produce isolated volume_keys."""
    thermal_study.clear_thermal_study_cache()
    try:
        # First solve: baseline ambient 25°C
        res_cool = power_service.run_power_thermal_solve(
            DEMO_BOARD,
            {"dx_mm": 2.0, "ambient_temp_c": 25.0},
            include_fields=False,
        )
        vk_cool = res_cool["volume_key"]
        assert isinstance(vk_cool, str) and len(vk_cool) >= 8

        # Second solve on the exact same board: ambient 65°C
        res_hot = power_service.run_power_thermal_solve(
            DEMO_BOARD,
            {"dx_mm": 2.0, "ambient_temp_c": 65.0},
            include_fields=False,
        )
        vk_hot = res_hot["volume_key"]
        assert vk_hot != vk_cool

        ox, oy = res_cool["origin_mm"]
        dx = res_cool["dx_mm"]
        cx = ox + res_cool["nx"] * dx * 0.5
        cy = oy + res_cool["ny"] * dx * 0.5

        probe_cool = power_service.run_power_probe_point(
            DEMO_BOARD,
            x_mm=cx,
            y_mm=cy,
            volume_key=vk_cool,
        )
        probe_hot = power_service.run_power_probe_point(
            DEMO_BOARD,
            x_mm=cx,
            y_mm=cy,
            volume_key=vk_hot,
        )
        assert probe_hot["top_temp_c"] - probe_cool["top_temp_c"] == pytest.approx(40.0, abs=1.5)

        # Unknown volume_key must raise explicitly in power_service (no silent fallback solve)
        with pytest.raises(ValueError, match="volume_key"):
            power_service.run_power_probe_point(
                DEMO_BOARD,
                x_mm=cx,
                y_mm=cy,
                volume_key="nonexistent-volume-key",
            )

        # Unknown volume_key in Bridge handler raises BridgeValidationError with THERMAL_VOLUME_NOT_FOUND
        handler = _DummyBridgeHandler(geometry_hash="demo-geom")
        with pytest.raises(BridgeValidationError) as exc_info:
            handler._handle_thermal_probe_point(
                {"x_mm": cx, "y_mm": cy, "volume_key": "nonexistent-volume-key"}
            )
        assert exc_info.value.error_code == "THERMAL_VOLUME_NOT_FOUND"
    finally:
        thermal_study.clear_thermal_study_cache()


@pytest.mark.integration
def test_mcp_and_bridge_forward_3d_and_transient_params() -> None:
    """Verify Bridge handlers and MCP tools forward volume_key, z_mm, time_s, snapshot_index."""
    from eprjphys.orchestration.board_cache import compute_geometry_hash, load_board_cached

    thermal_study.clear_thermal_study_cache()
    try:
        demo_geom_hash = compute_geometry_hash(load_board_cached(DEMO_BOARD))
        vol = _make_3d_transient_volume()
        vol["geometry_hash"] = demo_geom_hash
        with thermal_study._THERMAL_CACHE_LOCK:
            thermal_study._THERMAL_SPATIAL_CACHE[vol["volume_key"]] = vol
            thermal_study._THERMAL_SPATIAL_LATEST_BY_GEOM[vol["geometry_hash"]] = vol["volume_key"]

        handler = _DummyBridgeHandler(geometry_hash=vol["geometry_hash"])

        # Bridge handler: probe 3D solid at transient peak
        bridge_probe = handler._handle_thermal_probe_point(
            {
                "volume_key": vol["volume_key"],
                "x_mm": 8.0,
                "y_mm": 7.0,
                "z_mm": 3.0,
                "snapshot_index": 1,
            }
        )
        assert bridge_probe["ok"] is True
        assert bridge_probe["temp_c"] == pytest.approx(115.0, abs=0.05)
        assert bridge_probe["solid"]["solid_id"] == "HS1"

        # Bridge handler: cross-section at interpolated time_s=1.0
        bridge_cs = handler._handle_thermal_cross_section(
            {
                "volume_key": vol["volume_key"],
                "x0_mm": 1.0,
                "y0_mm": 7.0,
                "x1_mm": 17.0,
                "y1_mm": 7.0,
                "n_samples": 9,
                "time_s": 1.0,
            }
        )
        assert bridge_cs["ok"] is True
        assert bridge_cs["time_s"] == pytest.approx(1.0, abs=1e-5)
        assert len(bridge_cs["solids"]) == 1

        # MCP end-to-end with unknown volume_key and valid volume_key
        async def _run_mcp() -> None:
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
                            ok_res = await session.call_tool(
                                "eprjphys_power_probe_point",
                                {
                                    "board_path": str(DEMO_BOARD),
                                    "x_mm": 8.0,
                                    "y_mm": 7.0,
                                    "z_mm": 3.0,
                                    "time_s": 1.0,
                                    "volume_key": vol["volume_key"],
                                },
                            )
                            data = ok_res.structured_content
                            assert data["ok"] is True
                            assert data["temp_c"] == pytest.approx(70.0, abs=0.05)
                            assert data["solid"]["solid_id"] == "HS1"

                            bad_res = await session.call_tool(
                                "eprjphys_power_probe_point",
                                {
                                    "board_path": str(DEMO_BOARD),
                                    "x_mm": 8.0,
                                    "y_mm": 7.0,
                                    "volume_key": "missing-key-xyz",
                                },
                            )
                            assert bad_res.is_error is True or (
                                bad_res.structured_content
                                and bad_res.structured_content.get("ok") is False
                            )
                    finally:
                        tg.cancel_scope.cancel()

        anyio.run(_run_mcp)
    finally:
        thermal_study.clear_thermal_study_cache()
