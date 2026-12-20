"""Integration tests for P1 2-Resistor (2R) chip junction thermal modeling & reporting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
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
)
from eprjphys.core.units import oz_to_m
from eprjphys.pipeline import (
    intent_from_dict,
    intent_to_dict,
    run_analyze,
    run_board_analysis,
    run_report,
)
from eprjphys.report.summary import HotspotSummary, describe_device_junction

DEMO_BOARD = (
    Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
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
    assert "Device Junction Temperatures (2-Resistor Thermal Model)" in html_text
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
