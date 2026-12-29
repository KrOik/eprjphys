"""Real HTTP stage promotion, operator affinity, and refinement limits."""

import base64
import math

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_bytes, demo_board_path
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.server import thermal_study as study
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.power_service import run_power_thermal_solve
from eprjphys.solvers import mesh_25d
from eprjphys.solvers.thermal_25d import CachedThermalModel
from test_bridge_v03 import _post_json, _serve

pytestmark = pytest.mark.integration


@pytest.fixture
def post(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    study.clear_thermal_study_cache()
    server = create_bridge_server(
        port=0, quiet=True, cache_dir=tmp_path / "cache", enable_worker_isolation=True
    )
    with _serve(server) as (_, url):
        status, meta = _post_json(
            url + "/api/v1/inspect",
            dict(
                filename="board.epro2", content_base64=base64.b64encode(demo_board_bytes()).decode()
            ),
        )
        assert status == 200, meta
        token = meta["board_token"]
        with vault_key_scope(server.ephemeral_vault_key):
            board = server.board_cache.get(token).board
            assert compute_geometry_hash(load_board(demo_board_path())) == compute_geometry_hash(
                board
            )

        def request(watts=0.15, **kw):
            return _post_json(
                url + "/api/v1/board/thermal",
                dict(
                    board_token=token,
                    dx_mm=0.5,
                    ambient_temp_c=25,
                    radiation=True,
                    supersede_key="thermal:" + token,
                    devices=[dict(refdes="U1", dissipation_w=watts, package_family="LQFP-48")],
                    **kw,
                ),
            )

        yield request
    study.clear_thermal_study_cache()


def test_workspace_pressure_does_not_report_invalid_electrical_inputs(post, monkeypatch):
    def no_space(*args, **kwargs):
        raise study._ThermalMemoryLimit("thermal memory preflight")

    monkeypatch.setattr(study, "_check_thermal_workspace", no_space)
    status, result = post(stage="temperature")
    assert status == 400
    assert result["error_code"] == "THERMAL_MEMORY_LIMIT"
    assert "内存不足" in result["user_message"] and "1 mm" in result["user_message"]
    assert "电压" not in result["user_message"]


def test_http_affinity_and_promotion(post, monkeypatch):
    fields, responses = [], []
    solve = CachedThermalModel.solve_with_joule
    resistance = CachedThermalModel.compute_device_self_rth_c_per_w

    def record_field(model, *a, **kw):
        result = solve(model, *a, **kw)
        fields.append((model, model.heat_injection, model._lu_factor))
        return result

    def record_response(model):
        responses.append((model, model.heat_injection, model._lu_factor))
        return resistance(model)

    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", record_field)
    monkeypatch.setattr(CachedThermalModel, "compute_device_self_rth_c_per_w", record_response)
    quick = dict(stage="temperature", include_thermal_resistance=False, priority="interactive")
    finish = dict(stage="resistance", include_thermal_resistance=True, priority="normal")
    for i, watts in enumerate((0.15, 0.165), 1):
        status, preview = post(watts, **quick)
        assert status == 200, preview
        assert preview["fields"] and preview["thermal_stage"] == preview["stage"] == "temperature"
        assert preview["resistance_pending"] and not preview["thermal_resistance_included"]
        assert preview["devices"][0]["theta_ja_self_c_per_w"] is None
        assert preview["devices"][0]["cross_heating_rise_c"] is None
        assert post(watts, include_thermal_resistance=False) == (200, preview)
        assert len(responses) == i - 1
        status, full = post(watts, **finish)
        assert status == 200, full
        assert full["fields"] == preview["fields"]
        assert full["stage"] == full["thermal_stage"] == "full"
        assert not full["resistance_pending"] and full["thermal_resistance_included"]
        row = full["devices"][0]
        assert math.isfinite(row["theta_ja_self_c_per_w"]) and row["theta_ja_self_c_per_w"] > 0
        assert math.isfinite(row["cross_heating_rise_c"])
        assert post(watts, **quick) == post(watts) == post(watts, stage="full") == (200, full)
        assert len(fields) == len(responses) == i
        assert all(
            a is b is c for a, b, c in zip(fields[0], fields[-1], responses[-1], strict=True)
        )
    assert fields[0][2] is not None
    assert post(stage="temperature", include_thermal_resistance=True)[0] == 400
    assert post(include_thermal_resistance="false")[0] == 400


def test_mesh_limit_http_and_power_service(post, monkeypatch):
    limits = []
    grid = CachedBoardEntry.power_grid

    def observed(entry, pitch, limit, **kw):
        limits.append(limit)
        return grid(entry, pitch, limit, **kw)

    monkeypatch.setattr(CachedBoardEntry, "power_grid", observed)
    status, preview = post(stage="temperature", mesh_check=True)
    assert status == 200 and preview["mesh_pending"]
    status, full = post(stage="resistance", mesh_check=True)
    assert status == 200 and not full["mesh_pending"]
    assert len(full["mesh_history"]) >= 3
    assert set(limits) == {study.THERMAL_MESH_MAX_CELLS} == {1_600_000}
    assert post(stage="temperature", mesh_check=True) == (200, full)

    def check_grid(board, pitch, *, max_grid_cells):
        assert max_grid_cells == study.THERMAL_MESH_MAX_CELLS
        raise StopIteration

    monkeypatch.setattr(mesh_25d, "BoardDiscretization", check_grid)
    with pytest.raises(StopIteration):
        run_power_thermal_solve(
            demo_board_path(),
            dict(mesh_check=True, devices=[dict(refdes="U1", dissipation_w=0.15)]),
        )
