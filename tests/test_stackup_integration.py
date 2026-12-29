"""Integration tests for JLCPCB stackup presets, auto-detection, and impedance calculator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import PowerIntent, dump_power_intent, load_power_intent
from eprjphys.core.ir import StackupLayer
from eprjphys.core.stackup_presets import apply_stackup_preset, detect_stackup_preset
from eprjphys.pipeline import (
    compute_geometry_hash,
    intent_from_dict,
    intent_to_dict,
    run_analyze,
    run_impedance_scan,
    run_jlc_impedance_calc,
    run_validate,
)

DEMO_BOARD = (
    Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
)


def _rec(rtype: str, rid: str, payload: dict[str, object]) -> str:
    hdr = json.dumps({"type": rtype, "id": rid}, separators=(",", ":"))
    pl = json.dumps(payload, separators=(",", ":"))
    return f"{hdr}||{pl}|"


def _write_epcb2_with_preference(
    tmp_path: Path,
    *,
    preference_config: str = "JLC04161H-7628",
    loss_tangent: float = 0.015,
) -> Path:
    """Create a minimal 4-layer synthetic .epcb2 file with PREFERENCE and LAYER_PHYS."""
    lines = [
        _rec("META", "META", {"title": "StackupSynthBoard"}),
        _rec("PREFERENCE", "PREFERENCE", {"preferenceConfig": preference_config}),
        _rec(
            "LAYER",
            '["LAYER",1]',
            {"layerId": 1, "layerType": "TOP", "layerName": "Top Layer", "use": True},
        ),
        _rec(
            "LAYER",
            '["LAYER",15]',
            {"layerId": 15, "layerType": "PLANE", "layerName": "GND", "use": True},
        ),
        _rec(
            "LAYER",
            '["LAYER",16]',
            {"layerId": 16, "layerType": "PLANE", "layerName": "PWR", "use": True},
        ),
        _rec(
            "LAYER",
            '["LAYER",2]',
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "Bottom Layer", "use": True},
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",1]',
            {
                "zIndex": 1000,
                "thickness": 1.378,
                "material": "Outer layer thickness 1oz",
                "permittivity": 0,
                "lossTangent": 0,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",361]',
            {
                "zIndex": 1001,
                "thickness": 8.283,
                "material": "7628 RC49% 8.6mil",
                "permittivity": 4.4,
                "lossTangent": loss_tangent,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",15]',
            {
                "zIndex": 1002,
                "thickness": 0.598,
                "material": "Inner layer thickness",
                "permittivity": 0,
                "lossTangent": 0,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",362]',
            {
                "zIndex": 1003,
                "thickness": 41.929,
                "material": "1.1mm H/HOZ Copper",
                "permittivity": 4.6,
                "lossTangent": loss_tangent,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",16]',
            {
                "zIndex": 1004,
                "thickness": 0.598,
                "material": "Inner layer thickness",
                "permittivity": 0,
                "lossTangent": 0,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",363]',
            {
                "zIndex": 1005,
                "thickness": 8.283,
                "material": "7628 RC49% 8.6mil",
                "permittivity": 4.4,
                "lossTangent": loss_tangent,
            },
        ),
        _rec(
            "LAYER_PHYS",
            '["LAYER_PHYS",2]',
            {
                "zIndex": 1006,
                "thickness": 1.378,
                "material": "Outer layer thickness 1oz",
                "permittivity": 0,
                "lossTangent": 0,
            },
        ),
        _rec("NET", '["NET","GND"]', {}),
        _rec("NET", '["NET","CLK"]', {}),
        _rec(
            "POLY",
            "p_outline",
            {
                "polyType": "BOARD_OUTLINE",
                "layerId": 11,
                "path": [0, 0, 1000, 0, 1000, 1000, 0, 1000, 0, 0],
            },
        ),
        _rec(
            "FILL",
            "f_gnd",
            {"layerId": 15, "netName": "GND", "path": [0, 0, 1000, 0, 1000, 1000, 0, 1000, 0, 0]},
        ),
        _rec(
            "LINE",
            "l_clk",
            {
                "layerId": 1,
                "netName": "CLK",
                "startX": 100,
                "startY": 500,
                "endX": 900,
                "endY": 500,
                "width": 13.8,
            },
        ),
    ]
    epcb2 = tmp_path / "synth_stackup.epcb2"
    epcb2.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return epcb2


def test_ir_and_jlc_parser_preference_and_loss_tangent(tmp_path: Path) -> None:
    epcb2 = _write_epcb2_with_preference(
        tmp_path, preference_config="JLC04161H-7628", loss_tangent=0.016
    )
    board = load_jlc_board(epcb2)
    assert board.stackup_preset == "JLC04161H-7628"
    diels = [layer for layer in board.stackup if layer.kind == "dielectric"]
    assert len(diels) == 3
    assert all(layer.loss_tangent == pytest.approx(0.016) for layer in diels)

    det = detect_stackup_preset(board)
    assert det.preset_id == "JLC04161H-7628"
    assert det.confidence == pytest.approx(1.0)


def test_stackup_layer_optional_fields_backward_compat() -> None:
    layer = StackupLayer(name="Top", index=1, kind="copper", thickness_m=35e-6)
    assert layer.thermal_k_xy_w_per_mk is None
    assert layer.thermal_k_z_w_per_mk is None
    assert layer.loss_tangent is None


def test_power_intent_stackup_preset_roundtrip(tmp_path: Path) -> None:
    intent = PowerIntent(
        ambient_temp_c=30.0,
        ground_nets=["GND"],
        stackup_preset="JLC04162H-7628",
    )
    yaml_path = tmp_path / "power-intent.yaml"
    dump_power_intent(intent, yaml_path)
    loaded = load_power_intent(yaml_path)
    assert loaded.stackup_preset == "JLC04162H-7628"

    as_dict = intent_to_dict(loaded)
    assert as_dict["stackup_preset"] == "JLC04162H-7628"
    parsed, _ = intent_from_dict(as_dict)
    assert parsed.stackup_preset == "JLC04162H-7628"


def test_geometry_hash_tracks_stackup_preset() -> None:
    board = load_jlc_board(DEMO_BOARD)
    b_1610 = apply_stackup_preset(board, "JLC021610")
    b_1210 = apply_stackup_preset(board, "JLC021210")
    b_2oz = apply_stackup_preset(board, "JLC021620")

    h_orig = compute_geometry_hash(board)
    h_1610 = compute_geometry_hash(b_1610)
    h_1210 = compute_geometry_hash(b_1210)
    h_2oz = compute_geometry_hash(b_2oz)

    assert len({h_orig, h_1610, h_1210, h_2oz}) == 4


def test_pipeline_validate_presets_and_power_solve_copper_weight(tmp_path: Path) -> None:
    listing = run_validate(None, list_presets=True, layer_count=4)
    assert listing["count"] >= 4
    ids = {p["id"] for p in listing["presets"]}
    assert "JLC04161H-7628" in ids
    assert "JLC04161H-3313" in ids

    val = run_validate(DEMO_BOARD)
    assert val["valid_parse"] is True
    assert "stackup_detection" in val
    assert val["stackup_detection"]["inferred_layer_count"] == 2

    # 2oz outer copper preset must yield lower IR drop than 1oz outer copper preset.
    res_1oz = run_analyze(
        DEMO_BOARD, net="+5V", current_a=1.0, stackup_preset="JLC021610", dx_mm=1.0
    )
    res_2oz = run_analyze(
        DEMO_BOARD, net="+5V", current_a=1.0, stackup_preset="JLC021620", dx_mm=1.0
    )
    assert res_1oz["stackup_preset"] == "JLC021610"
    assert res_2oz["stackup_preset"] == "JLC021620"
    assert res_2oz["max_ir_drop_mv"] < res_1oz["max_ir_drop_mv"]

    # PowerIntent.stackup_preset from YAML is also honored automatically.
    intent_yaml = tmp_path / "intent.yaml"
    dump_power_intent(PowerIntent(stackup_preset="JLC021620"), intent_yaml)
    res_yaml = run_analyze(
        DEMO_BOARD,
        net="+5V",
        current_a=1.0,
        source_refs=["USB1"],
        sink_refs=["LDO1"],
        intent_path=intent_yaml,
        dx_mm=1.0,
    )
    assert res_yaml["stackup_preset"] == "JLC021620"
    assert res_yaml["max_ir_drop_mv"] == pytest.approx(res_2oz["max_ir_drop_mv"])


def test_pipeline_impedance_scan_and_jlc_calculator(tmp_path: Path) -> None:
    epcb2 = _write_epcb2_with_preference(tmp_path, preference_config="JLC04161H-7628")

    scan_coated = run_impedance_scan(
        epcb2,
        nets=["CLK"],
        stackup_preset="JLC04161H-7628",
        include_soldermask=True,
    )
    scan_bare = run_impedance_scan(
        epcb2,
        nets=["CLK"],
        stackup_preset="JLC04161H-7628",
        include_soldermask=False,
    )
    assert scan_coated["stackup_preset"] == "JLC04161H-7628"
    assert scan_bare["stackup_preset"] == "JLC04161H-7628"
    z_coated = scan_coated["single_ended"][0]["z0_ohm"]
    z_bare = scan_bare["single_ended"][0]["z0_ohm"]
    assert z_coated < z_bare

    # Standalone JLC calculator: forward and inverse synthesis
    fwd = run_jlc_impedance_calc(width_mm=0.35, preset_id="JLC04161H-7628")
    assert fwd["calculator_mode"] == "calculate"
    assert 45.0 <= fwd["z0_ohm"] <= 55.0

    syn = run_jlc_impedance_calc(target_ohm=50.0, preset_id="JLC04161H-7628")
    assert syn["calculator_mode"] == "synthesize"
    assert 0.30 <= syn["width_mm"] <= 0.42

    syn_diff = run_jlc_impedance_calc(
        target_ohm=90.0,
        differential=True,
        spacing_mm=0.15,
        preset_id="JLC04161H-3313",
    )
    assert syn_diff["calculator_mode"] == "synthesize"
    assert syn_diff["z_diff_ohm"] == pytest.approx(90.0, abs=1.0)


def test_cli_stackup_and_jlc_calculator(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["board", "validate", "--list-stackup-presets", "--layer-count", "4"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] >= 4

    rc = cli_main(["board", "validate", str(DEMO_BOARD), "--stackup-preset", "JLC021610"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stackup_preset"] == "JLC021610"
    assert "stackup_detection" in payload

    rc = cli_main(
        [
            "signal",
            "impedance",
            "--stackup-preset",
            "JLC04161H-7628",
            "--solve-width",
            "--target-ohm",
            "50",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["calculator_mode"] == "synthesize"
    assert payload["z0_ohm"] == pytest.approx(50.0, abs=0.5)

    rc = cli_main(
        [
            "signal",
            "impedance",
            "--stackup-preset",
            "JLC04161H-7628",
            "--calc-width-mm",
            "0.35",
            "--no-soldermask",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["calculator_mode"] == "calculate"
    assert payload["include_soldermask"] is False

    rc = cli_main(
        [
            "power",
            "solve",
            str(DEMO_BOARD),
            "--stackup-preset",
            "JLC021620",
            "--dx-mm",
            "1.0",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stackup_preset"] == "JLC021620"


@pytest.mark.integration
def test_mcp_stackup_and_jlc_calculator(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    mcp_board = tmp_path / "demo_mcp.epro2"
    mcp_board.write_bytes(DEMO_BOARD.read_bytes())

    res_list = client.call_dict(
        "eprjphys_board_validate",
        {"list_stackup_presets": True, "layer_count": 6},
    )
    assert res_list["ok"] is True
    assert res_list["count"] >= 2
    assert all(p["layer_count"] == 6 for p in res_list["presets"])

    res_val = client.call_dict(
        "eprjphys_board_validate",
        {"board_path": str(mcp_board), "stackup_preset": "JLC021210"},
    )
    assert res_val["ok"] is True, res_val
    assert res_val["stackup_preset"] == "JLC021210"
    assert "stackup_detection" in res_val

    res_calc = client.call_dict(
        "eprjphys_signal_impedance",
        {
            "stackup_preset": "JLC04161H-7628",
            "solve_width": True,
            "se_target_ohm": 50.0,
        },
    )
    assert res_calc["ok"] is True
    assert res_calc["calculator_mode"] == "synthesize"
    assert res_calc["z0_ohm"] == pytest.approx(50.0, abs=0.5)

    mcp_board_2oz = tmp_path / "demo_mcp_2oz.epro2"
    mcp_board_2oz.write_bytes(DEMO_BOARD.read_bytes())
    res_pwr = client.call_dict(
        "eprjphys_power_solve",
        {
            "board_path": str(mcp_board_2oz),
            "stackup_preset": "JLC021620",
            "dx_mm": 1.0,
        },
    )
    assert res_pwr["ok"] is True
    assert res_pwr["stackup_preset"] == "JLC021620"
