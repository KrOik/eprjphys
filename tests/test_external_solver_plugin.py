"""Tests for ExternalSolverBridgePlugin and P0/P1 plugin serialization helpers."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from eprjphys.core.intent import DevicePowerIntent, PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.plugin_contract import (
    EXTERNAL_CASE_SCHEMA_VERSION,
    EXTERNAL_REFERENCE_SCHEMA_VERSION,
    SUPPORTED_EXTERNAL_SOLVERS,
    ExternalSolverBridgePlugin,
    PluginActionError,
    PluginError,
    SolverPlugin,
    board_geometry_from_dict,
    board_geometry_to_dict,
    create_default_solver_registry,
    register_external_bridge,
    serialize_solver_result,
)
from eprjphys.solvers.thermal_25d import (
    DeviceThermalResult,
    Thermal25DResult,
    ThermalHotspot,
)


def _make_rich_board() -> BoardGeometry:
    """Create a synthetic 4-layer board with P0/P1 stackup, vias, pads, and components."""
    return BoardGeometry(
        name="bridge_test_board",
        source_eda="jlc-eprj3",
        stackup_preset="JLC04161H-7628",
        stackup_detection={"preset_id": "JLC04161H-7628", "confidence": 0.95},
        parse_warnings=["synthetic warning for roundtrip check"],
        stackup=[
            StackupLayer(
                name="TopLayer",
                index=0,
                kind="copper",
                thickness_m=35.0e-6,
                material="copper",
                layer_id=1,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
            StackupLayer(
                name="Prepreg_1",
                index=1,
                kind="dielectric",
                thickness_m=0.2104e-3,
                material="FR4_7628",
                permittivity=4.4,
                loss_tangent=0.02,
                thermal_k_xy_w_per_mk=0.85,
                thermal_k_z_w_per_mk=0.32,
            ),
            StackupLayer(
                name="Inner1_GND",
                index=2,
                kind="copper",
                thickness_m=17.5e-6,
                material="copper",
                layer_id=21,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
            StackupLayer(
                name="Core_1",
                index=3,
                kind="dielectric",
                thickness_m=1.065e-3,
                material="FR4_Core",
                permittivity=4.6,
                loss_tangent=0.018,
                thermal_k_xy_w_per_mk=0.80,
                thermal_k_z_w_per_mk=0.30,
            ),
            StackupLayer(
                name="BottomLayer",
                index=4,
                kind="copper",
                thickness_m=35.0e-6,
                material="copper",
                layer_id=2,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
        ],
        nets={
            "VCC_3V3": NetInfo(name="VCC_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
            "USB_DP": NetInfo(name="USB_DP", is_high_speed=True),
        },
        polygons=[
            CopperPolygon(
                net="VCC_3V3",
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="USB_DP",
                layer="TopLayer",
                start_mm=(5.0, 10.0),
                end_mm=(35.0, 10.0),
                width_mm=0.25,
            ),
        ],
        vias=[
            Via(
                net="VCC_3V3",
                x_mm=15.0,
                y_mm=10.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
            Via(
                net="GND",
                x_mm=20.0,
                y_mm=10.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
        ],
        pads=[
            Pad(
                refdes="J1",
                pin="1",
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=4.0,
                y_mm=10.0,
                width_mm=1.6,
                height_mm=1.6,
            ),
            Pad(
                refdes="U1",
                pin="1",
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=30.0,
                y_mm=10.0,
                width_mm=1.2,
                height_mm=1.2,
            ),
            Pad(
                refdes="U1",
                pin="2",
                net="GND",
                layer="TopLayer",
                x_mm=31.0,
                y_mm=10.0,
                width_mm=1.2,
                height_mm=1.2,
            ),
        ],
        components=[
            Component(
                refdes="J1",
                component_id="comp_j1",
                layer="TopLayer",
                x_mm=4.0,
                y_mm=10.0,
                footprint="HDR-TH_2P",
            ),
            Component(
                refdes="U1",
                component_id="comp_u1",
                layer="TopLayer",
                x_mm=30.0,
                y_mm=10.0,
                footprint="QFN-32-1EP_5x5mm",
            ),
            Component(
                refdes="U2",
                component_id="comp_u2",
                layer="TopLayer",
                x_mm=22.0,
                y_mm=6.0,
                footprint="SOT-23-5",
            ),
        ],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
        ),
        pours=[
            PourRegion(
                pour_id="pour_gnd",
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
            ),
        ],
        layer_id_to_name={1: "TopLayer", 21: "Inner1_GND", 2: "BottomLayer"},
    )


def _make_power_intent() -> PowerIntent:
    return PowerIntent(
        ambient_temp_c=30.0,
        stackup_preset="JLC04161H-7628",
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="VCC_3V3",
                nominal_voltage_v=3.3,
                max_current_a=2.5,
                source_refs=["J1"],
                load_refs=["U1"],
                return_gnd_net="GND",
                confirmed=True,
            ),
        ],
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=1.8,
                package_family="QFN-32",
                theta_jb_c_per_w=12.5,
                theta_jc_c_per_w=4.0,
                heatsink_rth_c_per_w=15.0,
                tj_max_c=125.0,
                confirmed=True,
            ),
            DevicePowerIntent(
                refdes="U2",
                dissipation_w=0.4,
                # Omit explicit theta_jb/theta_jc/tj_max to verify template enrichment
                confirmed=True,
            ),
        ],
    )


def test_registry_default_compatibility_and_external_bridge_opt_in() -> None:
    default_reg = create_default_solver_registry()
    assert [m.id for m in default_reg.list_plugins()] == [
        "dc_ir_25d",
        "return_path",
        "thermal_25d",
    ]
    assert not default_reg.has("external_bridge")

    ext_reg = create_default_solver_registry(include_external_bridge=True)
    assert [m.id for m in ext_reg.list_plugins()] == [
        "dc_ir_25d",
        "external_bridge",
        "return_path",
        "thermal_25d",
    ]
    plugin = ext_reg.get("external_bridge")
    assert isinstance(plugin, SolverPlugin)
    assert isinstance(plugin, ExternalSolverBridgePlugin)

    register_external_bridge(default_reg)
    assert default_reg.has("external_bridge")
    with pytest.raises(PluginError) as dup_exc:
        register_external_bridge(default_reg)
    assert dup_exc.value.error_code == "PLUGIN_ALREADY_REGISTERED"
    register_external_bridge(default_reg, replace=True)

    with pytest.raises(PluginActionError) as act_exc:
        ext_reg.execute("external_bridge", "unknown_action", {})
    assert act_exc.value.error_code == "PLUGIN_ACTION_UNSUPPORTED"


def test_board_and_thermal_result_p0_p1_serialization_roundtrip() -> None:
    board = _make_rich_board()
    serialized = board_geometry_to_dict(board)
    json_str = json.dumps(serialized, sort_keys=True, allow_nan=False)
    reloaded = board_geometry_from_dict(json.loads(json_str))

    assert reloaded.stackup_preset == "JLC04161H-7628"
    assert reloaded.stackup_detection == {"preset_id": "JLC04161H-7628", "confidence": 0.95}
    assert reloaded.parse_warnings == ["synthetic warning for roundtrip check"]
    prepreg = next(layer for layer in reloaded.stackup if layer.name == "Prepreg_1")
    assert prepreg.permittivity == pytest.approx(4.4)
    assert prepreg.loss_tangent == pytest.approx(0.02)
    assert prepreg.thermal_k_xy_w_per_mk == pytest.approx(0.85)
    assert prepreg.thermal_k_z_w_per_mk == pytest.approx(0.32)

    # Legacy dict without new optional fields still deserializes cleanly
    legacy_dict = dict(serialized)
    legacy_dict.pop("stackup_preset")
    legacy_dict.pop("stackup_detection")
    legacy_dict.pop("parse_warnings")
    legacy_dict["stackup"] = [
        {
            k: v
            for k, v in layer.items()
            if k not in ("loss_tangent", "thermal_k_xy_w_per_mk", "thermal_k_z_w_per_mk")
        }
        for layer in serialized["stackup"]
    ]
    legacy_board = board_geometry_from_dict(legacy_dict)
    assert legacy_board.stackup_preset is None
    assert legacy_board.stackup[1].loss_tangent is None

    # Thermal25DResult + DeviceThermalResult serialization
    dev_res = DeviceThermalResult(
        refdes="U1",
        layer="TopLayer",
        power_w=1.8,
        board_temp_c=52.0,
        junction_temp_c=71.2,
        tj_max_c=125.0,
        margin_c=53.8,
        over_temp=False,
        heat_to_board_w=1.54,
        heat_to_top_w=0.26,
        heat_to_board_ratio=1.54 / 1.8,
        model_kind="2r",
    )
    th_res = Thermal25DResult(
        layer_names=("TopLayer",),
        layer_z_mm=(0.0,),
        x_coords_mm=np.array([0.0, 1.0]),
        y_coords_mm=np.array([0.0, 1.0]),
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        temperature_c=np.full((1, 2, 2), 52.0),
        temp_rise_c=np.full((1, 2, 2), 27.0),
        power_map_w=np.zeros((1, 2, 2)),
        total_power_w=1.8,
        peak_temp_c=52.0,
        peak_temp_rise_c=27.0,
        mean_temp_c=52.0,
        hotspots=[
            ThermalHotspot(
                rank=1,
                layer="TopLayer",
                x_mm=1.0,
                y_mm=1.0,
                temperature_c=52.0,
                temp_rise_c=27.0,
                local_power_w_per_mm2=0.1,
            )
        ],
        solver_used="spsolve",
        residual_norm=1e-12,
        radiation_iterations=2,
        device_results=[dev_res],
    )
    th_json = serialize_solver_result(th_res)
    json.dumps(th_json, allow_nan=False)
    assert len(th_json["device_results"]) == 1
    assert th_json["device_results"][0]["refdes"] == "U1"
    assert th_json["device_results"][0]["junction_temp_c"] == pytest.approx(71.2)
    assert th_json["device_results"][0]["model_kind"] == "2r"
    assert th_json["device_results"][0]["over_temp"] is False


@pytest.mark.parametrize("target_solver", SUPPORTED_EXTERNAL_SOLVERS)
def test_external_bridge_export_case_all_solvers_deterministic(target_solver: str) -> None:
    registry = create_default_solver_registry(include_external_bridge=True)
    board = _make_rich_board()
    intent = _make_power_intent()

    pkg1 = registry.execute(
        "external_bridge",
        "export_case",
        {
            "board": board,
            "intent": intent,
            "target_solver": target_solver,
        },
    )
    pkg2 = registry.execute(
        "external_bridge",
        "export_case",
        {
            "board": board_geometry_to_dict(board),
            "intent": intent.to_compact_dict(),
            "target_solver": target_solver.upper(),
        },
    )

    dump1 = json.dumps(pkg1, sort_keys=True, allow_nan=False)
    dump2 = json.dumps(pkg2, sort_keys=True, allow_nan=False)
    assert dump1 == dump2

    assert pkg1["schema_version"] == EXTERNAL_CASE_SCHEMA_VERSION
    assert pkg1["target_solver"] == target_solver
    assert pkg1["board"]["ambient_temp_c"] == pytest.approx(30.0)
    assert pkg1["stackup"]["stackup_preset"] == "JLC04161H-7628"
    assert pkg1["stackup"]["copper_layer_count"] == 3

    prepreg = next(layer for layer in pkg1["stackup"]["layers"] if layer["name"] == "Prepreg_1")
    assert prepreg["permittivity"] == pytest.approx(4.4)
    assert prepreg["loss_tangent"] == pytest.approx(0.02)
    assert prepreg["thermal_k_xy_w_per_mk"] == pytest.approx(0.85)
    assert prepreg["thermal_k_z_w_per_mk"] == pytest.approx(0.32)

    assert [c["name"] for c in pkg1["copper_layers"]] == [
        "TopLayer",
        "Inner1_GND",
        "BottomLayer",
    ]
    assert len(pkg1["vias"]) == 2
    assert any(t["refdes"] == "J1" and t["role"] == "source" for t in pkg1["terminals"])
    assert any(t["refdes"] == "U1" and t["role"] == "sink" for t in pkg1["terminals"])

    dev_map = {d["refdes"]: d for d in pkg1["devices_2r"]}
    assert dev_map["U1"]["theta_jb_c_per_w"] == pytest.approx(12.5)
    assert dev_map["U1"]["theta_jc_c_per_w"] == pytest.approx(4.0)
    assert dev_map["U1"]["heatsink_rth_c_per_w"] == pytest.approx(15.0)
    assert dev_map["U1"]["tj_max_c"] == pytest.approx(125.0)
    assert dev_map["U1"]["spec_source"] == "explicit"

    # U2 had SOT-23-5 footprint and no explicit 2R values -> enriched from package template
    assert dev_map["U2"]["spec_source"] == "template"
    assert dev_map["U2"]["theta_jb_c_per_w"] is not None
    assert dev_map["U2"]["theta_jc_c_per_w"] is not None
    assert dev_map["U2"]["tj_max_c"] is not None


def test_external_bridge_export_case_net_filter_and_validation() -> None:
    registry = create_default_solver_registry(include_external_bridge=True)
    board = _make_rich_board()
    intent = _make_power_intent()

    pkg = registry.execute(
        "external_bridge",
        "export_case",
        {
            "board": board,
            "intent": intent,
            "net": "VCC_3V3",
            "target_solver": "fem_dc_3d",
        },
    )
    assert pkg["board"]["target_net"] == "VCC_3V3"
    assert [n["name"] for n in pkg["nets"]] == ["VCC_3V3"]
    assert all(v["net"] == "VCC_3V3" for v in pkg["vias"])
    assert len(pkg["vias"]) == 1
    assert all(t["net"] == "VCC_3V3" for t in pkg["terminals"])

    with pytest.raises(PluginActionError) as bad_solver:
        registry.execute(
            "external_bridge",
            "export_case",
            {"board": board, "target_solver": "not_a_real_solver"},
        )
    assert bad_solver.value.error_code == "PLUGIN_PAYLOAD_INVALID"

    with pytest.raises(PluginActionError) as bad_board:
        registry.execute("external_bridge", "export_case", {"board": "invalid"})
    assert bad_board.value.error_code == "PLUGIN_PAYLOAD_INVALID"


def test_external_bridge_import_reference_normalize_and_compare() -> None:
    registry = create_default_solver_registry(include_external_bridge=True)

    # 1. Normalization without actual_metrics
    norm = registry.execute(
        "external_bridge",
        "import_reference",
        {
            "case_id": "fem_dc_vcc_3v3_case",
            "domain": "dc-ir",
            "solver_source": "External 3D DC FEM",
            "metrics": {
                "max_ir_drop_mv": {"value": 18.0, "unit": "mV"},
                "effective_resistance_mohm": 7.2,
            },
            "units": {"effective_resistance_mohm": "mOhm"},
            "metadata": {"mesh_elements": 45000},
        },
    )
    json.dumps(norm, sort_keys=True, allow_nan=False)
    assert norm["schema_version"] == EXTERNAL_REFERENCE_SCHEMA_VERSION
    assert norm["domain"] == "dc_ir"
    assert norm["metrics"] == {"effective_resistance_mohm": 7.2, "max_ir_drop_mv": 18.0}
    assert norm["metric_specs"]["max_ir_drop_mv"]["unit"] == "mV"
    assert norm["metric_specs"]["effective_resistance_mohm"]["unit"] == "mOhm"
    assert norm["comparison"] is None
    assert norm["passed"] is None

    # 2. Passing comparison via benchmark_reference.evaluate_reference_case (dc_ir default 5% tol)
    pass_res = registry.execute(
        "external_bridge",
        "import_reference",
        {
            "case_id": "fem_dc_vcc_3v3_case",
            "domain": "dc_ir",
            "solver_source": "External 3D DC FEM",
            "metrics": {"max_ir_drop_mv": 20.0, "effective_resistance_mohm": 10.0},
            "actual_metrics": {"max_ir_drop_mv": 20.6, "effective_resistance_mohm": 9.8},
        },
    )
    assert pass_res["passed"] is True
    assert pass_res["comparison"]["passed"] is True
    assert pass_res["comparison"]["max_rel_err_pct"] == pytest.approx(3.0)

    # 3. Failing comparison (outside 5% tolerance)
    fail_res = registry.execute(
        "external_bridge",
        "import_reference",
        {
            "case_id": "fem_dc_vcc_3v3_case",
            "domain": "dc_ir",
            "solver_source": "External 3D DC FEM",
            "metrics": {"max_ir_drop_mv": 20.0},
            "actual_metrics": {"max_ir_drop_mv": 23.0},
        },
    )
    assert fail_res["passed"] is False
    assert fail_res["comparison"]["passed"] is False
    assert fail_res["comparison"]["metrics"][0]["status"] == "fail"

    # 4. List-format ReferenceMetric input with explicit tolerance band (3D thermal_steady)
    thermal_ref_res = registry.execute(
        "external_bridge",
        "import_reference",
        {
            "reference": {
                "case_id": "fem_thermal_qfn32_steady",
                "domain": "thermal_steady",
                "solver_source": "External 3D Thermal FEM",
                "metrics": [
                    {
                        "name": "u1_tj_c",
                        "expected": 85.0,
                        "unit": "C",
                        "tolerance": {"max_rel_err_pct": 10.0, "max_abs_err": 2.0},
                    }
                ],
            },
            "actual_metrics": {"u1_tj_c": 88.5, "extra_metric": 1.0},
        },
    )
    assert thermal_ref_res["passed"] is True
    assert thermal_ref_res["comparison"]["extra_actual_metrics"] == ["extra_metric"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"domain": "dc_ir", "solver_source": "External3DFEM", "metrics": {"v": 1.0}},
        {
            "case_id": "c1",
            "domain": "invalid_domain",
            "solver_source": "External3DFEM",
            "metrics": {"v": 1.0},
        },
        {"case_id": "c1", "domain": "dc_ir", "solver_source": "", "metrics": {"v": 1.0}},
        {"case_id": "c1", "domain": "dc_ir", "solver_source": "External3DFEM", "metrics": {}},
        {"case_id": "c1", "domain": "dc_ir", "solver_source": "External3DFEM", "metrics": {"v": True}},
        {"case_id": "c1", "domain": "dc_ir", "solver_source": "External3DFEM", "metrics": {"v": math.nan}},
        {
            "case_id": "c1",
            "domain": "dc_ir",
            "solver_source": "External3DFEM",
            "metrics": {"v": 1.0},
            "default_rel_tol": -0.1,
        },
        {
            "case_id": "c1",
            "domain": "dc_ir",
            "solver_source": "External3DFEM",
            "metrics": {"v": 1.0},
            "actual_metrics": {"v": math.inf},
        },
    ],
)
def test_external_bridge_import_reference_rejects_invalid_payloads(
    bad_payload: dict[str, object],
) -> None:
    registry = create_default_solver_registry(include_external_bridge=True)
    with pytest.raises(PluginActionError) as exc:
        registry.execute("external_bridge", "import_reference", bad_payload)
    assert exc.value.error_code == "PLUGIN_PAYLOAD_INVALID"
