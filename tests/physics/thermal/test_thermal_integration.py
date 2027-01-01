"""Thermal MCP, HTTP bridge, CLI, 2R integration, escape, ground-return, HTTP stages, and
P2 calibration tests."""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely
import shapely as sh
from pydantic import ValidationError

from conftest import McpSyncTestClient
from eprjphys.adapters import load_board
from eprjphys.cli.main import main
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    ThermalEnvironmentIntent,
    draft_power_intent_from_board,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import oz_to_m
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_bytes, demo_board_path
from eprjphys.mcp.schemas.power import PowerThermalSolveRequest
from eprjphys.orchestration.analysis import run_board_analysis
from eprjphys.orchestration.intent_io import intent_from_dict
from eprjphys.pipeline import (
    compute_geometry_hash,
    intent_to_dict,
    run_analyze,
    run_bench,
    run_report,
)
from eprjphys.report.summary import HotspotSummary, describe_device_junction
from eprjphys.server import thermal_study as study
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.thermal_inputs import joule_inputs, thermal_options
from eprjphys.server.thermal_study import clear_thermal_study_cache
from eprjphys.services.power_service import run_power_thermal_solve
from eprjphys.solvers import mesh_25d
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
)
from eprjphys.solvers.thermal_escape import _barrel, evaluate
from helpers.bridge_http import _post_json, _serve

pytestmark = pytest.mark.integration


# ===========================================================================
# Source: test_thermal_unified_and_fixes.py
# ===========================================================================

T_1OZ = oz_to_m(1.0)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return tuple(shapely.box(x0, y0, x1, y1).exterior.coords)


def test_mcp_power_thermal_catalog_and_solve() -> None:
    """MCP eprjphys_power_thermal_catalog and eprjphys_power_thermal_solve work end-to-end."""
    clear_thermal_study_cache()
    demo_path = str(demo_board_path())
    client = McpSyncTestClient()

    cat = client.call_dict("eprjphys_power_thermal_catalog", {"board_path": demo_path})
    assert cat["ok"] is True
    assert len(cat["components"]) >= 1
    assert "board_ref" in cat

    solved = client.call_dict(
        "eprjphys_power_thermal_solve",
        {
            "board_ref": cat["board_ref"],
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "convection": "forced",
            "airflow": 2.0,
            "devices": [
                {
                    "refdes": "LDO1",
                    "package_family": "SOT-23-5",
                    "dissipation_w": 0.4,
                    "theta_jb_c_per_w": 42,
                    "theta_jc_c_per_w": 70,
                    "tj_max_c": 125,
                }
            ],
        },
    )
    assert solved["ok"] is True
    assert abs(solved["heat_balance_error_w"]) < 1e-6
    ldo = next(d for d in solved["devices"] if d["refdes"] == "LDO1")
    assert ldo["junction_temp_c"] > ldo["board_temp_c"] > 25.0
    assert len(ldo.get("derating_curve", [])) >= 2


def test_review_fix_intent_io_and_mcp_exclude_unset_thermal_env(tmp_path: Path) -> None:
    """intent_from_dict preserves thermal_env/thermal_model_source; MCP inherits
    intent.thermal_env."""
    clear_thermal_study_cache()
    parsed, _ = intent_from_dict(
        {
            "ambient_temp_c": 40.0,
            "thermal_env": {"convection": "forced", "airflow_m_per_s": 3.5},
            "devices": [
                {
                    "refdes": "LDO1",
                    "dissipation_w": 0.4,
                    "thermal_model_source": "Datasheet Rev B",
                }
            ],
        }
    )
    assert parsed.thermal_env is not None
    assert parsed.thermal_env.convection == "forced"
    assert parsed.thermal_env.airflow_m_per_s == pytest.approx(3.5)
    assert parsed.devices[0].thermal_basis == "Datasheet Rev B"

    # Preserves base_intent.thermal_env when omitted from dict
    preserved, _ = intent_from_dict({"ambient_temp_c": 35.0}, base_intent=parsed)
    assert preserved.thermal_env is not None
    assert preserved.thermal_env.convection == "forced"

    # MCP eprjphys_power_thermal_solve must NOT clobber intent.thermal_env / ambient_temp_c
    # with defaults
    intent_yaml = tmp_path / "env_intent.yaml"
    dump_power_intent(
        PowerIntent(
            ambient_temp_c=40.0,
            thermal_env=ThermalEnvironmentIntent(
                convection="forced",
                airflow_m_per_s=3.5,
                airflow_side="both",
                radiation=False,
            ),
            devices=[
                DevicePowerIntent(
                    "LDO1",
                    dissipation_w=0.4,
                    package_family="SOT-23-5",
                    confirmed=True,
                )
            ],
        ),
        intent_yaml,
    )
    client = McpSyncTestClient()
    solved = client.call_dict(
        "eprjphys_power_thermal_solve",
        {
            "board_path": str(demo_board_path()),
            "intent_path": str(intent_yaml),
            "dx_mm": 1.0,
        },
    )
    assert solved["ok"] is True
    assert solved["min_temp_c"] >= 40.0
    assert solved["h_conv_top_w_per_m2k"] > 15.0
    # Verify ambient_temp_c=40.0 from intent was NOT overwritten by schema default 25.0
    solved_25 = client.call_dict(
        "eprjphys_power_thermal_solve",
        {
            "board_path": str(demo_board_path()),
            "intent_path": str(intent_yaml),
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
        },
    )
    assert solved["peak_temp_c"] == pytest.approx(solved_25["peak_temp_c"] + 15.0, abs=0.5)


# ===========================================================================
# Source: test_thermal_2r_integration.py
# ===========================================================================

DEMO_BOARD = (
    Path(__file__).resolve().parents[3] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
)


def _make_board_with_ic_footprints() -> BoardGeometry:
    """Build a synthetic 2-layer board with recognizable JLC/KiCad power IC footprints."""
    outline = BoardOutline(
        exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0), (0.0, 0.0))
    )
    stackup = [
        StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=oz_to_m(1.0)),
        StackupLayer(
            name="FR4_1",
            index=2,
            kind="dielectric",
            thickness_m=1.5e-3,
            material="FR4",
            permittivity=4.5,
            thermal_k_xy_w_per_mk=0.8,
            thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=oz_to_m(1.0)),
    ]
    polygons = [
        CopperPolygon(
            net="VDD_3V3",
            layer="TopLayer",
            exterior_mm=((2.0, 5.0), (38.0, 5.0), (38.0, 25.0), (2.0, 25.0), (2.0, 5.0)),
        ),
        CopperPolygon(
            net="GND",
            layer="BottomLayer",
            exterior_mm=((2.0, 2.0), (38.0, 2.0), (38.0, 28.0), (2.0, 28.0), (2.0, 2.0)),
        ),
    ]
    traces = [
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(6.0, 15.0),
            end_mm=(30.0, 15.0),
            width_mm=2.0,
        )
    ]
    components = [
        Component(
            refdes="U1",
            component_id="c_u1",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            footprint="QFN-24_L4.0-W4.0-P0.50-TL-EP",
            value="BUCK_3V3",
        ),
        Component(
            refdes="VR1",
            component_id="c_vr1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=15.0,
            footprint="SOT-223-3_L6.5-W3.4",
            value="AMS1117-3.3",
        ),
        Component(
            refdes="Q1",
            component_id="c_q1",
            layer="TopLayer",
            x_mm=30.0,
            y_mm=15.0,
            footprint="DFN-5x6-EP",
            value="NMOS",
        ),
        Component(
            refdes="R1",
            component_id="c_r1",
            layer="TopLayer",
            x_mm=35.0,
            y_mm=15.0,
            footprint="R0603",
            value="10k",
        ),
    ]
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            width_mm=2.5,
            height_mm=2.5,
        ),
        Pad(
            refdes="VR1",
            pin="2",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=15.0,
            width_mm=2.0,
            height_mm=2.0,
        ),
        Pad(
            refdes="Q1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=30.0,
            y_mm=15.0,
            width_mm=2.0,
            height_mm=2.0,
        ),
        Pad(
            refdes="R1",
            pin="1",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=35.0,
            y_mm=15.0,
            width_mm=0.8,
            height_mm=0.8,
        ),
        Pad(
            refdes="U1",
            pin="EP",
            net="GND",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=15.0,
            width_mm=2.6,
            height_mm=2.6,
        ),
    ]
    return BoardGeometry(
        name="Thermal2RSynthBoard",
        stackup=stackup,
        nets={
            "VDD_3V3": NetInfo(name="VDD_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        polygons=polygons,
        traces=traces,
        pads=pads,
        components=components,
        outline=outline,
    )


def test_device_power_intent_2r_yaml_and_dict_roundtrip(tmp_path: Path) -> None:
    dev = DevicePowerIntent(
        refdes="U1",
        dissipation_w=1.5,
        theta_ja_c_per_w=38.0,
        package_family="QFN-4x4-EP",
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=3.5,
        heatsink_rth_c_per_w=15.0,
        tj_max_c=125.0,
        layer="TopLayer",
        footprint_size_mm=(4.0, 4.0),
        confirmed=True,
    )
    intent = PowerIntent(ambient_temp_c=25.0, ground_nets=["GND"], devices=[dev])
    yaml_path = tmp_path / "power-intent.yaml"
    dump_power_intent(intent, yaml_path)
    loaded = load_power_intent(yaml_path)

    assert len(loaded.devices) == 1
    d = loaded.devices[0]
    assert d.package_family == "QFN-4x4-EP"
    assert d.theta_jb_c_per_w == pytest.approx(12.0)
    assert d.theta_jc_c_per_w == pytest.approx(3.5)
    assert d.heatsink_rth_c_per_w == pytest.approx(15.0)
    assert d.tj_max_c == pytest.approx(125.0)
    assert d.footprint_size_mm == (4.0, 4.0)

    as_dict = intent_to_dict(loaded)
    assert as_dict["devices"][0]["package_family"] == "QFN-4x4-EP"
    assert as_dict["devices"][0]["theta_jb_c_per_w"] == pytest.approx(12.0)
    parsed, _ = intent_from_dict(as_dict)
    assert parsed.devices[0].package_family == "QFN-4x4-EP"
    assert parsed.devices[0].heatsink_rth_c_per_w == pytest.approx(15.0)


def test_draft_power_intent_from_board_auto_drafts_2r_devices() -> None:
    board = _make_board_with_ic_footprints()
    intent = draft_power_intent_from_board(board)

    by_ref = {d.refdes: d for d in intent.devices}
    assert set(by_ref) == {"Q1", "U1", "VR1"}
    assert "R1" not in by_ref

    u1 = by_ref["U1"]
    assert u1.dissipation_w is None
    assert u1.confirmed is False
    assert u1.package_family == "QFN-4x4-EP"
    assert u1.theta_jb_c_per_w is not None and u1.theta_jb_c_per_w > 0.0
    assert u1.theta_jc_c_per_w is not None and u1.theta_jc_c_per_w > 0.0
    assert u1.tj_max_c == pytest.approx(125.0)
    assert u1.footprint_size_mm == (4.0, 4.0)

    vr1 = by_ref["VR1"]
    assert vr1.package_family == "SOT-223"
    assert vr1.dissipation_w is None
    assert vr1.confirmed is False

    q1 = by_ref["Q1"]
    assert q1.package_family == "DFN-5x6-EP"
    assert q1.dissipation_w is None
    assert q1.confirmed is False


def test_pipeline_2r_junction_solver_and_heatsink_trend(tmp_path: Path) -> None:
    board = _make_board_with_ic_footprints()

    intent_no_hs = PowerIntent(
        ambient_temp_c=25.0,
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VDD_3V3",
                nominal_voltage_v=3.3,
                max_current_a=2.0,
                source_refs=["U1"],
                load_refs=["Q1"],
                confirmed=True,
            )
        ],
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=2.0,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=12.0,
                theta_jc_c_per_w=3.0,
                tj_max_c=125.0,
                confirmed=True,
            )
        ],
    )
    bundle_no_hs = run_board_analysis(
        board,
        net="VDD_3V3",
        intent=intent_no_hs,
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    assert bundle_no_hs.coupled_result is not None
    dev_res = bundle_no_hs.coupled_result.thermal_result.device_results
    assert len(dev_res) == 1
    r0 = dev_res[0]
    assert r0.refdes == "U1"
    assert r0.model_kind == "2r"
    assert r0.junction_temp_c > r0.board_temp_c
    assert r0.heat_to_board_w + r0.heat_to_top_w == pytest.approx(2.0, rel=1e-3)

    # Adding a top heatsink lowers T_j and shifts heat fraction toward the top path.
    intent_hs = PowerIntent(
        ambient_temp_c=25.0,
        ground_nets=["GND"],
        rails=intent_no_hs.rails,
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=2.0,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=12.0,
                theta_jc_c_per_w=3.0,
                heatsink_rth_c_per_w=10.0,
                tj_max_c=125.0,
                confirmed=True,
            )
        ],
    )
    bundle_hs = run_board_analysis(
        board,
        net="VDD_3V3",
        intent=intent_hs,
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    assert bundle_hs.coupled_result is not None
    r_hs = bundle_hs.coupled_result.thermal_result.device_results[0]
    assert r_hs.junction_temp_c < r0.junction_temp_c
    assert r_hs.heat_to_board_ratio < r0.heat_to_board_ratio


def test_demo_board_2r_pipeline_html_cli_and_mcp(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Intent targeting U1 on the demo board with high dissipation to exercise 2R + HTML table.
    intent_yaml = tmp_path / "demo_2r_intent.yaml"
    dump_power_intent(
        PowerIntent(
            ambient_temp_c=25.0,
            ground_nets=["GND"],
            devices=[
                DevicePowerIntent(
                    refdes="U1",
                    dissipation_w=1.8,
                    package_family="SOT-223",
                    theta_jb_c_per_w=15.0,
                    theta_jc_c_per_w=12.0,
                    tj_max_c=125.0,
                    confirmed=True,
                )
            ],
        ),
        intent_yaml,
    )

    res = run_analyze(
        DEMO_BOARD,
        intent_path=intent_yaml,
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    et = res["electro_thermal"]
    assert "device_junctions" in et
    assert len(et["device_junctions"]) == 1
    dj = et["device_junctions"][0]
    assert dj["refdes"] == "U1"
    assert dj["model_kind"] == "2r"
    assert dj["junction_temp_c"] > dj["board_temp_c"]
    assert et["max_junction_temp_c"] == pytest.approx(dj["junction_temp_c"])

    # HTML report includes the Device Junction Temperatures section
    out_html = tmp_path / "report_2r.html"
    rep = run_report(
        DEMO_BOARD,
        out_html,
        intent_path=intent_yaml,
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    assert Path(rep["output_html"]).is_file()
    html_text = out_html.read_text(encoding="utf-8")
    assert 'id="device-junction-panel"' in html_text
    assert "器件结温分析（双热阻模型）" in html_text
    assert "U1" in html_text

    # CLI power solve --coupled --intent surfaces device_junctions
    rc = cli_main(
        [
            "power",
            "solve",
            str(DEMO_BOARD),
            "--intent",
            str(intent_yaml),
            "--coupled",
            "--dx-mm",
            "1.0",
            "--skip-return-path",
        ]
    )
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["electro_thermal"]["device_junctions"][0]["refdes"] == "U1"

    # MCP eprjphys_power_solve surfaces device_junctions
    mcp_res = McpSyncTestClient().call_dict(
        "eprjphys_power_solve",
        {
            "board_path": str(DEMO_BOARD),
            "intent_path": str(intent_yaml),
            "coupled": True,
            "dx_mm": 1.0,
            "skip_return_path": True,
        },
    )
    assert mcp_res["ok"] is True
    assert mcp_res["electro_thermal"]["device_junctions"][0]["refdes"] == "U1"


def test_summary_describe_device_junction_and_hotspot_summary() -> None:
    d_ok = describe_device_junction(
        refdes="U1",
        layer="TopLayer",
        power_w=0.5,
        board_temp_c=40.0,
        junction_temp_c=52.0,
        tj_max_c=125.0,
        margin_c=73.0,
        over_temp=False,
        heat_to_board_ratio=0.82,
        model_kind="2r",
    )
    assert d_ok["severity_level"] == "ok"
    assert "82%" in d_ok["explanation"]

    d_err = describe_device_junction(
        refdes="U2",
        layer="TopLayer",
        power_w=3.0,
        board_temp_c=95.0,
        junction_temp_c=135.0,
        tj_max_c=125.0,
        margin_c=-10.0,
        over_temp=True,
        heat_to_board_ratio=0.75,
        model_kind="2r",
    )
    assert d_err["severity_level"] == "error"
    assert d_err["over_temp"] is True

    hs = HotspotSummary(
        board_name="Demo",
        max_ir_drop_mv=12.5,
        steady_temp_c=95.0,
        device_junctions=[d_err],
    )
    compact = hs.to_compact_dict()
    assert len(compact["device_junctions"]) == 1
    assert compact["device_junctions"][0]["refdes"] == "U2"


# ===========================================================================
# Source: test_thermal_entrypoints.py
# ===========================================================================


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


@pytest.fixture(scope="module")
def demo_board():
    return load_board(demo_board_path())


@pytest.fixture(scope="module")
def demo_board_b64():
    return base64.b64encode(demo_board_bytes()).decode()


def test_builtin_import_and_explicit_watts_share_boundary_and_load(tmp_path, demo_board_b64):
    peaks = []
    upload = dict(
        filename="renamed.epro2",
        content_base64=demo_board_b64,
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


def test_joule_only_scales_the_selected_rail_and_preserves_device_budget(demo_board):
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
    board = demo_board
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


# ===========================================================================
# Source: test_thermal_ground_return.py
# ===========================================================================


@pytest.fixture(scope="module")
def thermal_bridge(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("thermal_bridge")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("EPRJPHYS_HOME", str(tmp_path))
        mp.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
        mp.setenv("EPRJPHYS_TELEMETRY", "0")
        server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
        with _serve(server) as (_, url):
            yield server, url


@pytest.mark.parametrize(
    ("net", "voltage", "source", "load", "amps"),
    [("+5V", 5, "USB1", "LDO1", 0.3), ("3V3", 3.3, "LDO1", "U1", 0.004)],
)
def test_demo_return_copper_heats_at_default_and_finer_spacing(
    thermal_bridge,
    net,
    voltage,
    source,
    load,
    amps,
):
    _, url = thermal_bridge
    status, inspected = _post_json(url + "/api/v1/inspect", {"sample": "builtin"})
    assert status == 200, inspected
    endpoint = url + "/api/v1/board/thermal"
    request = dict(
        board_token=inspected["board_token"],
        ambient_temp_c=25,
        devices=[dict(refdes="U1", dissipation_w=0.3)],
        stage="temperature",
        joule=True,
        net=net,
        source_refs=[source],
        sink_refs=[load],
        voltage_v=voltage,
        current_a=amps,
    )
    status, supply_only = _post_json(endpoint, dict(request, dx_mm=0.5, include_loop_gnd=False))
    assert status == 200, supply_only
    assert supply_only["ground_joule_power_w"] == 0
    assert supply_only["return_net"] is None

    for pitch in (0.5, 0.25):
        status, coupled = _post_json(endpoint, dict(request, dx_mm=pitch, include_loop_gnd=True))
        assert status == 200, coupled
        assert coupled["dx_mm"] == pytest.approx(pitch)
        assert coupled["return_net"] == "GND"
        assert coupled["ground_joule_power_w"] > 0
        assert coupled["supply_joule_power_w"] > 0
        assert coupled["joule_power_w"] == pytest.approx(
            coupled["ground_joule_power_w"] + coupled["supply_joule_power_w"]
        )
        assert coupled["heat_balance_ok"] and coupled["feedback_converged"]
        if pitch == 0.5:
            assert coupled["joule_power_w"] > supply_only["joule_power_w"]


def _rectangle(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


@pytest.mark.parametrize("loads", [["U2"], ["U1", "U2"]])
def test_subcell_ground_gap_rejects_a_load_with_no_return(thermal_bridge, loads):
    server, url = thermal_bridge
    board = BoardGeometry(
        "Open return",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        outline=BoardOutline(_rectangle(0, 0, 6, 3)),
        polygons=[
            CopperPolygon("3V3", "Top", _rectangle(0.5, 0.75, 5.5, 1.25)),
            # The 20 µm insulating gap is wholly inside one 0.5 mm cell.
            CopperPolygon("GND", "Top", _rectangle(0.5, 1.75, 3.19, 2.25)),
            CopperPolygon("GND", "Top", _rectangle(3.21, 1.75, 5.5, 2.25)),
        ],
        pads=[
            Pad(ref, pin, net, "Top", x, y, 0.4, 0.4)
            for ref, x in (("J1", 1), ("U1", 2), ("U2", 5))
            for pin, net, y in (("1", "3V3", 1), ("2", "GND", 2))
        ],
    )
    with vault_key_scope(server.ephemeral_vault_key):
        server.board_cache.put(CachedBoardEntry("open", "open.epro2", board, PowerIntent()))

    endpoint = url + "/api/v1/board/thermal"
    request = dict(
        board_token="open",
        stage="temperature",
        devices=[],
        dx_mm=0.5,
        joule=True,
        current_a=0.3,
        net="3V3",
        source_refs=["J1"],
        sink_refs=loads,
    )
    status, supply_only = _post_json(endpoint, dict(request, include_loop_gnd=False))
    assert status == 200, supply_only

    status, open_loop = _post_json(endpoint, dict(request, include_loop_gnd=True))
    assert status == 400, open_loop
    assert open_loop["error_code"] == "GROUND_RETURN_DISCONNECTED"
    assert "回流网络 GND" in open_loop["user_message"]
    assert "负载 U2" in open_loop["user_message"]
    assert "不连通" in open_loop["user_message"]


# ===========================================================================
# Source: test_thermal_http_stages.py
# ===========================================================================


@pytest.fixture
def post(tmp_path, monkeypatch, demo_board, demo_board_b64):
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
            dict(filename="board.epro2", content_base64=demo_board_b64),
        )
        assert status == 200, meta
        token = meta["board_token"]
        with vault_key_scope(server.ephemeral_vault_key):
            board = server.board_cache.get(token).board
            assert compute_geometry_hash(demo_board) == compute_geometry_hash(board)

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


# ===========================================================================
# Source: test_thermal_escape.py
# ===========================================================================


def test_parallel_barrels_require_destination_fill():
    pad = Pad("A", "9", "0V", "front", 0, 0, 3, 2)
    plane = sh.box(-5, -5, 5, 5)
    vias = [Via("0V", x, 0, 0.25, 0.5, "front", "rear") for x in [-0.5, 0.5, 3]]
    atlas = SimpleNamespace(
        layers=["front", "rear"],
        spans={"0V": [(v, ["front", "rear"]) for v in vias]},
        z={"front": 0, "rear": 1},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [pad],
        function=lambda p: "EP",
    )
    (row,) = evaluate(ctx)
    assert row["inside_count"] == row["connected_count"] == 2
    assert row["via_centroid_offset_mm"] == 0
    assert row["minimum_pitch_mm"] == 1
    assert row["drill_area_fraction"] == pytest.approx(0.01636, abs=0.00001)
    assert row["assumed_stackup"]
    assert row["sinks"][0]["parallel_k_w"] == pytest.approx(
        _barrel(0.25, 20e-6, 1)["theta_k_w"] / 2
    )
    atlas.plane = lambda *_: sh.box(0, 0, 0.1, 0.1)
    (row,) = evaluate(ctx)
    assert row["connected_count"] == 0 and row["status"] == "review"
    assert _barrel(0.25, 0, 1) is None


@pytest.mark.parametrize(
    "option,ok",
    [
        ("(property pad_prop_testpoint)", True),
        ("", False),
        ("(property pad_prop_testpoint) (layers F.Paste)", False),
    ],
)
def test_only_explicit_bare_contact_has_no_fab(tmp_path, option, ok):
    p = tmp_path / "a.kicad_pcb"
    p.write_text(f"""(kicad_pcb (footprint "probe" (layer "F.Cu") (at 0 0)
    (property "Reference" "X") (attr exclude_from_bom exclude_from_pos_files)
    (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
    (pad "1" smd circle {option} (size 1 1))))""")
    row, _ = check_assembly(read_root(p))
    assert bool(row["no_body"]) is ok
    assert row["coverage"]["courtyard"]["checked"] == 1
    assert (row["status"] == "pass") is ok


def test_padless_inner_plane_via_and_zero_area_pad_guard():
    pad = Pad("A", "9", "GND", "front", 0, 0, 3, 2)
    plane = sh.box(-5, -5, 5, 5)
    # Via with pad_mm == drill_mm (e.g. non-functional pad removal on inner plane)
    padless_via = Via("GND", 0.0, 0.0, 0.3, 0.3, "front", "inner")
    atlas = SimpleNamespace(
        layers=["front", "inner"],
        spans={"GND": [(padless_via, ["front", "inner"])]},
        z={"front": 0.0, "inner": 0.2},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [pad],
        function=lambda p: "EP",
    )
    (row,) = evaluate(ctx)
    assert row["connected_count"] == 1
    assert row["status"] == "pass"

    # Zero-area degenerate pad must not raise ZeroDivisionError
    zero_pad = Pad("A", "10", "GND", "front", 0, 0, 0.0, 0.0)
    ctx_zero = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [zero_pad],
        function=lambda p: "EP",
    )
    (row_zero,) = evaluate(ctx_zero)
    assert row_zero["drill_area_fraction"] == 0.0


# ===========================================================================
# Source: test_calibrate_p2.py
# ===========================================================================


def _write_reference_json(path: Path, *, actual_ir_mv: float, actual_z0_ohm: float) -> Path:
    payload = {
        "cases": [
            {
                "case_id": "siwave_dc_ir_demo",
                "domain": "dc_ir",
                "solver_source": "ANSYS_SIwave",
                "description": "Synthetic DC IR reference comparison",
                "metrics": [
                    {
                        "name": "max_ir_drop_mv",
                        "expected": 50.0,
                        "unit": "mV",
                        "tolerance": {"max_rel_err_pct": 5.0},
                    }
                ],
            },
            {
                "case_id": "polar_z0_demo",
                "domain": "impedance",
                "solver_source": "Polar_Si9000",
                "description": "Synthetic Z0 reference comparison",
                "metrics": [
                    {
                        "name": "z0_ohm",
                        "expected": 50.0,
                        "unit": "ohm",
                        "tolerance": {"max_rel_err_pct": 5.0},
                    }
                ],
            },
        ],
        "actuals_by_case": {
            "siwave_dc_ir_demo": {"max_ir_drop_mv": actual_ir_mv},
            "polar_z0_demo": {"z0_ohm": actual_z0_ohm},
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_pipeline_run_bench_includes_jlc_and_2r_calibration() -> None:
    res = run_bench(force_refresh=True)
    # Backward-compatible keys
    assert res["benchmark"] == "1oz_straight_trace_50mm_x_2mm_3A"
    assert res["relative_error_pct"] <= 1.0
    assert res["electro_thermal_converged"] is True
    assert "analytical_ir_drop_mv" in res
    assert "fvm_ir_drop_mv" in res
    assert "steady_temp_c" in res

    # New P2 calibration suites
    assert res["passed"] is True
    assert res["jlc_impedance_calibration"]["passed"] is True
    assert res["thermal_2r_calibration"]["passed"] is True
    assert res["via_barrel_analytical_calibration"]["passed"] is True
    assert res["thermal_1d_conduction_calibration"]["passed"] is True
    assert res["straight_trace_refinement_calibration"]["passed"] is True
    assert res["lcorner_conduction_calibration"]["passed"] is True
    assert res["electro_thermal_fixed_point_calibration"]["passed"] is True
    for optional_key in (
        "skfem_lshape_busbar_calibration",
        "dowell_multilayer_ac_loss_calibration",
        "proximity_2d_pair_ac_loss_calibration",
        "skfem_3d_thick_copper_calibration",
        "skfem_3d_filled_via_calibration",
    ):
        assert optional_key in res
        if res[optional_key] is not None:
            assert res[optional_key]["passed"] is True
    assert "reference_calibration" not in res


def test_cli_kit_calibrate_builtin_and_reference_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli_main(["kit", "benchmark"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True
    assert out["jlc_impedance_calibration"]["passed"] is True
    assert out["thermal_2r_calibration"]["passed"] is True

    # Passing external reference JSON (within 5% tolerance)
    pass_json = _write_reference_json(
        tmp_path / "ref_pass.json",
        actual_ir_mv=51.0,
        actual_z0_ohm=49.2,
    )
    rc = cli_main(["kit", "benchmark", "--reference-json", str(pass_json)])
    assert rc == 0
    out_pass = json.loads(capsys.readouterr().out)
    assert out_pass["passed"] is True
    assert out_pass["reference_calibration"]["passed"] is True
    assert out_pass["reference_calibration"]["total_cases"] == 2
    assert out_pass["reference_calibration"]["passed_cases"] == 2

    # Failing external reference JSON (IR drop off by 20%, exceeds 5% tolerance)
    fail_json = _write_reference_json(
        tmp_path / "ref_fail.json",
        actual_ir_mv=60.0,
        actual_z0_ohm=49.5,
    )
    rc = cli_main(["kit", "benchmark", "--reference-json", str(fail_json)])
    assert rc == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["ok"] is False
    out_fail = json.loads(captured.out)
    assert out_fail["passed"] is False
    assert out_fail["reference_calibration"]["passed"] is False
    assert out_fail["reference_calibration"]["passed_cases"] == 1


def test_mcp_kit_calibrate_builtin_and_reference_json(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    res = client.call_dict("eprjphys_kit_benchmark", {})
    assert res["ok"] is True
    assert res["passed"] is True
    assert res["jlc_impedance_calibration"]["passed"] is True
    assert res["thermal_2r_calibration"]["passed"] is True

    pass_json = _write_reference_json(
        tmp_path / "mcp_ref_pass.json",
        actual_ir_mv=50.5,
        actual_z0_ohm=50.2,
    )
    res_pass = client.call_dict("eprjphys_kit_benchmark", {"reference_json": str(pass_json)})
    assert res_pass["ok"] is True
    assert res_pass["passed"] is True
    assert res_pass["reference_calibration"]["passed"] is True

    fail_json = _write_reference_json(
        tmp_path / "mcp_ref_fail.json",
        actual_ir_mv=50.5,
        actual_z0_ohm=62.0,
    )
    res_fail = client.call_dict("eprjphys_kit_benchmark", {"reference_json": str(fail_json)})
    assert res_fail["ok"] is True
    assert res_fail["passed"] is False
    assert res_fail["reference_calibration"]["passed"] is False
