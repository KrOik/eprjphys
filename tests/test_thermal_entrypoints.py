"""Checks for identical, read-only heat inputs across board entry points."""

import base64
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from conftest import McpSyncTestClient
from eprjphys.adapters import load_board
from eprjphys.cli.main import main
from eprjphys.core.intent import PowerIntent, ThermalEnvironmentIntent
from eprjphys.demo import demo_board_bytes, demo_board_path
from eprjphys.mcp.schemas.power import PowerThermalSolveRequest
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.thermal_inputs import joule_inputs, thermal_options
from eprjphys.server.thermal_study import clear_thermal_study_cache
from eprjphys.services.power_service import run_power_thermal_solve
from test_bridge_v03 import _post_json, _serve


@pytest.fixture(autouse=True)
def isolated_thermal_home(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    clear_thermal_study_cache()
    yield
    clear_thermal_study_cache()


def _check_demo(result):
    rows = {d["refdes"]: d for d in result["devices"]}
    assert len(result["devices"]) == len(rows) == 2
    assert rows["U1"]["power_w"] == pytest.approx(3.3 * 0.004)
    assert rows["LDO1"]["power_w"] == pytest.approx((5 - 3.3) * 0.004 + 5 * 40e-6)
    assert result["ambient_temp_c"] == 35
    assert result["joule_power_w"] == 0
    assert result["total_thermal_power_w"] == pytest.approx(0.0202)
    assert result["heat_balance_ok"] and result["boundary_converged"]
    assert result["ambient_heat_w"] == pytest.approx(0.0202, rel=1e-4)
    assert result["max_junction_temp_c"] is None
    assert result["peak_rise_c"] == pytest.approx(result["peak_temp_c"] - 35)
    for d in rows.values():
        assert d["temperature_kind"] == "board_only"
        assert d["heat_source_kind"] == "component_area"
        assert d["heat_to_board_w"] == pytest.approx(d["power_w"])
        assert d["junction_temp_c"] is None and d["margin_c"] is None
        assert 35 < d["board_temp_c"] <= result["peak_temp_c"]
    return result["peak_temp_c"]


def test_builtin_import_and_explicit_watts_share_boundary_and_load(tmp_path):
    peaks = []
    upload = dict(
        filename="renamed.epro2",
        content_base64=base64.b64encode(demo_board_bytes()).decode(),
    )
    for index, payload in enumerate(({"sample": "builtin"}, upload)):
        # Use separate inspection sessions to exclude board-token and result cache hits.
        clear_thermal_study_cache()
        server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / f"c{index}")
        with _serve(server) as (_, url):
            status, meta = _post_json(url + "/api/v1/inspect", payload)
            assert status == 200, meta
            target = url + "/api/v1/board/thermal"
            opts = dict(board_token=meta["board_token"], ambient_temp_c=35, dx_mm=0.5)
            status, body = _post_json(target, opts)
            assert status == 200, body.get("error")
            peaks.append(_check_demo(body))
            assert {d["power_source"] for d in body["devices"]} == {"assumed_scenario"}

            explicit = [
                dict(refdes="U1", dissipation_w=0.0132),
                dict(refdes="LDO1", dissipation_w=0.007),
            ]
            status, body = _post_json(target, dict(opts, devices=explicit))
            assert status == 200, body.get("error")
            peaks.append(_check_demo(body))
            assert {d["power_source"] for d in body["devices"]} == {"user_manual"}
            assert _post_json(target, dict(opts, devices=[]))[0] == 400
            # The copper-path example has a stress current. It is never a fallback.
            assert _post_json(target, dict(opts, joule=True, net="3V3"))[0] == 400
    assert peaks == pytest.approx([peaks[0]] * len(peaks), abs=1e-6)


def test_cli_watts_and_mcp_actual_current_match_and_fan_reduces_peak(capsys, tmp_path):
    path = str(demo_board_path())
    output = tmp_path / "out" / "thermal.json"
    args = ["power", "thermal-solve", path, "--ambient-c", "35", "--dx-mm", "0.5"]
    assert main([*args, "--device-powers", "U1=0.0132,LDO1=0.007", "--out-json", str(output)]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli == json.loads(output.read_text(encoding="utf-8"))
    assert "fields" not in cli
    peak = _check_demo(cli)
    client = McpSyncTestClient()
    mcp = client.call_dict(
        "eprjphys_power_thermal_solve",
        dict(
            board_path=path,
            ambient_temp_c=35,
            dx_mm=0.5,
            devices=[
                dict(refdes="U1", operating_current_a=0.004),
                dict(refdes="LDO1", operating_current_a=0.004),
            ],
        ),
    )
    assert mcp["ok"] is True, mcp
    assert _check_demo(mcp) == pytest.approx(peak, abs=1e-6)
    assert main([*args, "--device-current", "U1=0.004,LDO1=0.004", "--airflow", "1.5"]) == 0
    cooled = json.loads(capsys.readouterr().out)
    assert 35 < _check_demo(cooled) < peak
    assert main(["power", "thermal-catalog", path]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert {r["ref"] for r in catalog["components"] if r.get("auto_enable_heat")} == {"U1", "LDO1"}


@pytest.mark.parametrize("invalid", [None, False, True, -1.0, 0.0, float("nan"), float("inf")])
def test_joule_heat_requires_a_real_current(invalid):
    with pytest.raises(ValueError, match="实际负载电流"):
        thermal_options(dict(joule=True, net="3V3", current_a=invalid), PowerIntent(), dict)
    if invalid is not None:
        with pytest.raises(ValidationError):
            PowerThermalSolveRequest(current_a=invalid, joule=True, net="3V3")


def test_board_cooling_inheritance_and_explicit_replacement():
    intent = PowerIntent(
        ambient_temp_c=40,
        thermal_env=ThermalEnvironmentIntent(
            convection="forced",
            airflow_m_per_s=3,
            airflow_side="top",
            radiation=False,
        ),
    )

    def never():
        pytest.fail("An explicit list must never be repopulated from suggested values.")

    data = dict(devices=[dict(refdes="U1", dissipation_w=0.5)])
    default = thermal_options(data, intent, never)
    assert default["ambient_temp_c"] == 40 and default["airflow"] == 3
    assert default["airflow_side"] == "top" and not default["radiation"]
    changed = thermal_options(dict(data, convection="horizontal", ambient_temp_c=35), intent, never)
    assert changed["ambient_temp_c"] == 35
    assert "airflow" not in changed and "airflow_side" not in changed
    assert "convection" not in data
    assert thermal_options(dict(devices=[]), intent, never)["devices"] == []


def test_joule_only_scales_the_selected_rail_and_preserves_device_budget():
    data = dict(
        ambient_temp_c=35,
        dx_mm=0.5,
        joule=True,
        net="3V3",
        source_refs=["LDO1"],
        sink_refs=["U1"],
        current_a=0.004,
    )
    terminals = ("3V3", ["LDO1"], ["U1"], 3.3, 0.004)
    board = load_board(demo_board_path())
    old = SimpleNamespace(sink_currents={"U1": 0.5}, sink_weights={})
    scaled = joule_inputs(board, data, terminals, old)
    assert scaled["sink_currents"] == {"U1": 0.004}
    assert old.sink_currents["U1"] == 0.5
    for amps in (0.5, 0.001, False, float("nan")):
        with pytest.raises(ValueError, match="分流"):
            joule_inputs(board, dict(data, sink_currents={"U1": amps}), terminals, old)
    with pytest.raises(ValueError, match="分流"):
        joule_inputs(board, dict(data, sink_weights={"LDO1": 1.0}), terminals, old)
    explicit = joule_inputs(board, dict(data, sink_weights={"U1": 1.0}), terminals, old)
    assert explicit["sink_currents"] is None
    combined = run_power_thermal_solve(demo_board_path(), data)
    assert combined["heat_balance_ok"] and 0 < combined["joule_power_w"] < 1e-4
    assert combined["device_power_w"] == pytest.approx(0.0202)
    assert combined["total_thermal_power_w"] == pytest.approx(0.0202 + combined["joule_power_w"])
    copper = run_power_thermal_solve(demo_board_path(), dict(data, devices=[]))
    assert copper["device_power_w"] == 0
    assert copper["total_thermal_power_w"] == pytest.approx(copper["joule_power_w"])
    assert 0 < copper["joule_power_w"] < 1e-4
