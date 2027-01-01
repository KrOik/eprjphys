"""Regression tests for multi-node interconnect activation across orchestration, schemas, multi-rail, and reports."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.orchestration.analysis import apply_device_thermal_overrides
from eprjphys.orchestration.intent_io import intent_from_dict, intent_to_dict
from eprjphys.orchestration.summaries import build_html_report_data, bundle_to_compact_dict
from eprjphys.orchestration.thermal_schemas import (
    InterconnectConfigInput,
    ThermalSolveOptions,
    ThermalTrialDeviceSpec,
)
from eprjphys.orchestration.thermal_study import _devices, _trial_heat_sources
from eprjphys.report.html_report import render_interactive_html_report
from eprjphys.report.summary import describe_device_junction
from eprjphys.server.bridge.analysis import (
    BridgeValidationError,
    _parse_device_thermal_overrides_from_req,
)
from eprjphys.solvers.pdn_multirail import device_intents_to_heat_sources
from eprjphys.solvers.thermal_25d import (
    DeviceThermalResult,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)

pytestmark = pytest.mark.unit


def _make_qfn16_pads(ref: str = "U1", cx: float = 15.0, cy: float = 15.0) -> list[Pad]:
    pads = [Pad(ref, "17", "GND", "Top", cx, cy, 3.0, 3.0)]
    pin = 1
    for off in np.linspace(-1.5, 1.5, 4):
        pads.append(Pad(ref, str(pin), f"S{pin}", "Top", cx + float(off), cy - 2.4, 0.35, 0.8))
        pin += 1
        pads.append(Pad(ref, str(pin), f"S{pin}", "Top", cx + float(off), cy + 2.4, 0.35, 0.8))
        pin += 1
        pads.append(Pad(ref, str(pin), f"S{pin}", "Top", cx - 2.4, cy + float(off), 0.8, 0.35))
        pin += 1
        pads.append(Pad(ref, str(pin), f"S{pin}", "Top", cx + 2.4, cy + float(off), 0.8, 0.35))
        pin += 1
    return pads


def _make_bga_pads(ref: str = "U2", cx: float = 15.0, cy: float = 15.0, grid_n: int = 6) -> list[Pad]:
    pads: list[Pad] = []
    coords = (np.arange(grid_n) - 0.5 * (grid_n - 1)) * 0.8
    idx = 1
    for r, dy in enumerate(coords):
        for c, dx in enumerate(coords):
            pads.append(
                Pad(
                    ref,
                    f"R{r}C{c}",
                    "GND" if (1 <= r <= grid_n - 2 and 1 <= c <= grid_n - 2) else f"IO{idx}",
                    "Top",
                    cx + float(dx),
                    cy + float(dy),
                    0.36,
                    0.36,
                )
            )
            idx += 1
    return pads


def _make_soic8_pads(ref: str = "U3", cx: float = 15.0, cy: float = 15.0) -> list[Pad]:
    pads: list[Pad] = []
    pin = 1
    for y in np.linspace(cy - 1.905, cy + 1.905, 4):
        pads.append(Pad(ref, str(pin), "GND" if pin in (1, 2) else f"S{pin}", "Top", cx - 2.6, float(y), 1.4, 0.6))
        pin += 1
    for y in np.linspace(cy - 1.905, cy + 1.905, 4):
        pads.append(Pad(ref, str(pin), f"S{pin}", "Top", cx + 2.6, float(y), 1.4, 0.6))
        pin += 1
    return pads


def _make_comp(
    refdes: str,
    value: str,
    footprint: str,
    x_mm: float = 15.0,
    y_mm: float = 15.0,
) -> Component:
    return Component(
        refdes=refdes,
        component_id=f"cmp_{refdes}",
        layer="Top",
        x_mm=x_mm,
        y_mm=y_mm,
        footprint=footprint,
        value=value,
    )


def _make_board(
    components: list[Component],
    pads: list[Pad],
    vias: list[Via] | None = None,
) -> BoardGeometry:
    outline = ((0.0, 0.0), (30.0, 0.0), (30.0, 30.0), (0.0, 30.0))
    return BoardGeometry(
        name="multi_node_repro",
        stackup=[
            StackupLayer(name="Top", kind="copper", thickness_m=35e-6, index=0),
            StackupLayer(name="Core", kind="dielectric", thickness_m=1.53e-3, index=1),
            StackupLayer(name="Bottom", kind="copper", thickness_m=35e-6, index=2),
        ],
        outline=BoardOutline(exterior_mm=outline),
        components=components,
        pads=pads,
        vias=vias or [],
        polygons=[
            CopperPolygon("GND", "Bottom", outline),
        ],
    )


def _solve_board_thermal(board: BoardGeometry, sources: list[HeatSourceSpec], dx_mm: float = 1.0):
    x = np.arange(0.5 * dx_mm, 30.0, dx_mm)
    y = np.arange(0.5 * dx_mm, 30.0, dx_mm)
    layers = [
        ThermalLayerSpec(
            name="Top",
            z_mm=0.0,
            copper_thickness_m=35e-6,
            copper_fill=np.full((len(y), len(x)), 0.3, dtype=np.float64),
        ),
        ThermalLayerSpec(
            name="Bottom",
            z_mm=1.6,
            copper_thickness_m=35e-6,
            copper_fill=np.ones((len(y), len(x)), dtype=np.float64),
        ),
    ]
    mats = ThermalMaterialProps(include_radiation=False)
    return solve_thermal_25d(layers, x, y, dx_mm, dx_mm, heat_sources=sources, materials=mats)


def test_qfn16_trial_heat_sources_activates_multinode_matching_direct_extraction() -> None:
    """2W QFN-16 reproduction board runs epad_leads multi-node by default in _trial_heat_sources."""
    comp = _make_comp("U1", "BUCK_IC", "QFN-16-EP")
    vias = [Via("GND", 14.5, 14.5, 0.3, 0.6, "Top", "Bottom"), Via("GND", 15.5, 15.5, 0.3, 0.6, "Top", "Bottom")]
    board = _make_board([comp], _make_qfn16_pads(), vias=vias)

    dev = DevicePowerIntent(
        refdes="U1",
        dissipation_w=2.0,
        package_family="QFN-16",
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=20.0,
        tj_max_c=125.0,
    )
    direct_sources = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=[dev]))
    assert len(direct_sources) == 1
    assert direct_sources[0].jesd51_footprint_coupling is False
    assert direct_sources[0].pad_groups is not None
    assert direct_sources[0].pad_groups.package_kind == "epad_leads"
    assert direct_sources[0].interconnect is not None
    assert direct_sources[0].interconnect.via_wick_fraction > 0.0

    raw = {
        "U1": {
            "refdes": "U1",
            "dissipation_w": 2.0,
            "package_family": "QFN-16",
            "theta_jb_c_per_w": 12.0,
            "theta_jc_c_per_w": 20.0,
            "tj_max_c": 125.0,
        }
    }
    metadata = {"U1": {"role": "ic", "family": "QFN-16"}}
    trial_sources, kinds, _areas = _trial_heat_sources(board, [dev], raw, metadata)
    assert kinds["U1"] == "package_2r"
    assert trial_sources[0].jesd51_footprint_coupling is False
    assert trial_sources[0].pad_groups is not None
    assert trial_sources[0].pad_groups.package_kind == "epad_leads"
    assert trial_sources[0].interconnect is not None
    assert trial_sources[0].interconnect.via_wick_fraction == pytest.approx(
        direct_sources[0].interconnect.via_wick_fraction
    )

    res_direct = _solve_board_thermal(board, direct_sources)
    res_trial = _solve_board_thermal(board, trial_sources)
    d_direct = res_direct.device_results[0]
    d_trial = res_trial.device_results[0]

    assert d_trial.network_topology == "epad_leads"
    assert d_direct.network_topology == "epad_leads"
    assert d_trial.case_top_temp_c is not None
    assert d_trial.heat_to_epad_w is not None and d_trial.heat_to_epad_w > 0.0
    assert d_trial.heat_to_leads_w is not None and d_trial.heat_to_leads_w > 0.0
    assert d_trial.psi_jt_implied_c_per_w is not None
    assert d_trial.junction_temp_c == pytest.approx(d_direct.junction_temp_c, rel=1e-3)
    assert d_trial.heat_to_epad_w == pytest.approx(d_direct.heat_to_epad_w, rel=1e-3)


def test_trial_heat_sources_legacy_2r_opt_out_and_override_merging() -> None:
    """Explicit interconnect_mode='legacy_2r' forces legacy 2R; overrides merge on top of auto via wicking."""
    comp = _make_comp("U1", "BUCK_IC", "QFN-16-EP")
    vias = [Via("GND", 15.0, 15.0, 0.3, 0.6, "Top", "Bottom")]
    board = _make_board([comp], _make_qfn16_pads(), vias=vias)
    metadata = {"U1": {"role": "ic", "family": "QFN-16"}}

    # 1) Legacy 2R opt-out
    raw_legacy = {
        "U1": {
            "refdes": "U1",
            "dissipation_w": 2.0,
            "theta_jb_c_per_w": 12.0,
            "theta_jc_c_per_w": 20.0,
            "interconnect_mode": "legacy_2r",
        }
    }
    devs_legacy = _devices(board, [raw_legacy["U1"]])
    sources_legacy, _, _ = _trial_heat_sources(board, devs_legacy, raw_legacy, metadata)
    assert sources_legacy[0].jesd51_footprint_coupling is True
    res_legacy = _solve_board_thermal(board, sources_legacy)
    assert res_legacy.device_results[0].network_topology == "legacy_2r"

    # 2) Interconnect + psi/theta_jc_bottom overrides merged on top of auto via wicking
    raw_override = {
        "U1": {
            "refdes": "U1",
            "dissipation_w": 2.0,
            "theta_jb_c_per_w": 12.0,
            "theta_jc_c_per_w": 20.0,
            "theta_jc_bottom_c_per_w": 3.5,
            "psi_jt_c_per_w": 1.8,
            "psi_jb_c_per_w": 10.5,
            "interconnect": {"void_fraction": 0.25, "leadframe_alloy": "alloy42"},
        }
    }
    devs_ov = _devices(board, [raw_override["U1"]])
    sources_ov, _, _ = _trial_heat_sources(board, devs_ov, raw_override, metadata)
    src = sources_ov[0]
    assert src.jesd51_footprint_coupling is False
    assert src.theta_jc_bottom_c_per_w == pytest.approx(3.5)
    assert src.psi_jt_c_per_w == pytest.approx(1.8)
    assert src.psi_jb_c_per_w == pytest.approx(10.5)
    assert src.interconnect is not None
    assert src.interconnect.void_fraction == pytest.approx(0.25)
    assert src.interconnect.leadframe_alloy == "alloy42"
    assert src.interconnect.via_wick_fraction > 0.0  # preserved auto-extracted via wicking


def test_generic_package_and_pad_heat_only_guardrails() -> None:
    """Generic packages use legacy_2r without error; pad_heat_only rejects interconnect overrides."""
    comp = _make_comp("U9", "CUSTOM_IC", "GENERIC-1PAD")
    pads = [Pad("U9", "1", "VCC", "Top", 15.0, 15.0, 2.0, 2.0)]
    board = _make_board([comp], pads)
    raw = {
        "U9": {
            "refdes": "U9",
            "dissipation_w": 1.0,
            "theta_jb_c_per_w": 25.0,
            "theta_jc_c_per_w": 30.0,
        }
    }
    devs = _devices(board, [raw["U9"]])
    sources, _, _ = _trial_heat_sources(board, devs, raw, {"U9": {"role": "ic", "family": None}})
    assert sources[0].jesd51_footprint_coupling is True
    res = _solve_board_thermal(board, sources)
    assert res.device_results[0].network_topology == "legacy_2r"

    # pad_heat_only must reject interconnect overrides
    raw_bad = {
        "U9": {
            "refdes": "U9",
            "dissipation_w": 1.0,
            "pad_heat_only": True,
            "interconnect": {"void_fraction": 0.1},
        }
    }
    devs_bad = _devices(board, [raw_bad["U9"]])
    with pytest.raises(ValueError):
        _trial_heat_sources(board, devs_bad, raw_bad, {"U9": {"role": "ic", "family": None}})


def test_pdn_multirail_activates_multinode_for_qfn_bga_leaded_and_honors_legacy() -> None:
    """device_intents_to_heat_sources activates multi-node for QFN/BGA/SOIC and honors legacy_2r."""
    comp_qfn = _make_comp("U1", "BUCK", "QFN-16-EP")
    vias = [Via("GND", 15.0, 15.0, 0.3, 0.6, "Top", "Bottom")]
    board_qfn = _make_board([comp_qfn], _make_qfn16_pads(), vias=vias)

    dev_qfn = DevicePowerIntent(
        refdes="U1",
        dissipation_w=2.0,
        package_family="QFN-16",
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=20.0,
        theta_jc_bottom_c_per_w=2.5,
        psi_jt_c_per_w=1.2,
        psi_jb_c_per_w=11.0,
        interconnect={"void_fraction": 0.15},
    )
    srcs = device_intents_to_heat_sources(board_qfn, [dev_qfn])
    assert len(srcs) == 1
    s = srcs[0]
    assert s.jesd51_footprint_coupling is False
    assert s.pad_groups is not None and s.pad_groups.package_kind == "epad_leads"
    assert s.interconnect is not None
    assert s.interconnect.void_fraction == pytest.approx(0.15)
    assert s.interconnect.via_wick_fraction > 0.0
    assert s.theta_jc_bottom_c_per_w == pytest.approx(2.5)
    assert s.psi_jt_c_per_w == pytest.approx(1.2)
    assert s.psi_jb_c_per_w == pytest.approx(11.0)

    res = _solve_board_thermal(board_qfn, srcs)
    dr = res.device_results[0]
    assert dr.network_topology == "epad_leads"
    assert dr.case_top_temp_c is not None
    assert dr.heat_to_epad_w is not None and dr.heat_to_leads_w is not None
    assert dr.psi_jt_implied_c_per_w is not None

    # Explicit legacy_2r opt-out in multi-rail
    dev_qfn_legacy = DevicePowerIntent(
        refdes="U1", dissipation_w=2.0, package_family="QFN-16",
        theta_jb_c_per_w=12.0, theta_jc_c_per_w=20.0, interconnect_mode="legacy_2r",
    )
    srcs_leg = device_intents_to_heat_sources(board_qfn, [dev_qfn_legacy])
    assert srcs_leg[0].jesd51_footprint_coupling is True

    # BGA multi-rail
    board_bga = _make_board(
        [_make_comp("U2", "SOC", "BGA-36")],
        _make_bga_pads(),
    )
    dev_bga = DevicePowerIntent(refdes="U2", dissipation_w=3.0, theta_jb_c_per_w=10.0, theta_jc_c_per_w=15.0)
    srcs_bga = device_intents_to_heat_sources(board_bga, [dev_bga])
    assert srcs_bga[0].jesd51_footprint_coupling is False
    assert srcs_bga[0].pad_groups is not None and srcs_bga[0].pad_groups.package_kind == "bga"

    # Leaded SOIC multi-rail
    board_soic = _make_board(
        [_make_comp("U3", "OPAMP", "SOIC-8")],
        _make_soic8_pads(),
    )
    dev_soic = DevicePowerIntent(refdes="U3", dissipation_w=0.8, theta_jb_c_per_w=40.0, theta_jc_c_per_w=35.0)
    srcs_soic = device_intents_to_heat_sources(board_soic, [dev_soic])
    assert srcs_soic[0].jesd51_footprint_coupling is False
    assert srcs_soic[0].pad_groups is not None and srcs_soic[0].pad_groups.package_kind == "leaded"


def test_strict_schemas_and_bridge_override_validation() -> None:
    """ThermalTrialDeviceSpec & InterconnectConfigInput accept valid overrides and forbid unknown keys."""
    payload = {
        "refdes": "U1",
        "dissipation_w": 2.0,
        "theta_jb_c_per_w": 12.0,
        "theta_jc_c_per_w": 20.0,
        "theta_jc_bottom_c_per_w": 3.0,
        "psi_jt_c_per_w": 1.5,
        "psi_jb_c_per_w": 11.2,
        "interconnect_mode": "auto",
        "interconnect": {
            "void_fraction": 0.2,
            "stencil_coverage": 0.7,
            "leadframe_alloy": "alloy42",
            "lead_style": "qfn",
            "bga_ball_height_mm": 0.28,
        },
    }
    spec = ThermalTrialDeviceSpec.model_validate(payload)
    assert spec.theta_jc_bottom_c_per_w == pytest.approx(3.0)
    assert spec.psi_jt_c_per_w == pytest.approx(1.5)
    assert spec.psi_jb_c_per_w == pytest.approx(11.2)
    assert spec.interconnect_mode == "auto"
    assert spec.interconnect is not None
    assert spec.interconnect.void_fraction == pytest.approx(0.2)
    assert spec.interconnect.leadframe_alloy == "alloy42"

    opts = ThermalSolveOptions.model_validate({"devices": [payload]})
    assert opts.devices is not None and len(opts.devices) == 1

    # Unknown top-level key still raises extra_forbidden
    with pytest.raises(ValidationError) as exc_top:
        ThermalTrialDeviceSpec.model_validate({**payload, "bogus_key": 1})
    assert "extra_forbidden" in str(exc_top.value)

    # Unknown nested interconnect key still raises extra_forbidden
    with pytest.raises(ValidationError) as exc_ic:
        InterconnectConfigInput.model_validate({"void_fraction": 0.1, "bad_nested": 2})
    assert "extra_forbidden" in str(exc_ic.value)

    # Bridge override parser & intent round-trip
    parsed = _parse_device_thermal_overrides_from_req({"devices": [payload]})
    assert parsed is not None and parsed["U1"]["interconnect"]["void_fraction"] == pytest.approx(0.2)
    with pytest.raises(BridgeValidationError):
        _parse_device_thermal_overrides_from_req(
            {"devices": [{"refdes": "U1", "interconnect": {"unknown_x": 1}}]}
        )

    merged_intent = apply_device_thermal_overrides(PowerIntent(), parsed)
    ser = intent_to_dict(merged_intent)
    round_trip, _ = intent_from_dict(ser)
    rt_u1 = round_trip.devices[0]
    assert rt_u1.theta_jc_bottom_c_per_w == pytest.approx(3.0)
    assert rt_u1.psi_jt_c_per_w == pytest.approx(1.5)
    assert rt_u1.psi_jb_c_per_w == pytest.approx(11.2)
    assert rt_u1.interconnect_mode == "auto"
    assert rt_u1.interconnect == payload["interconnect"]


def test_html_report_summary_json_and_describe_device_junction_multinode() -> None:
    """HTML reports, JSON summaries, and describe_device_junction render all multi-node readouts."""
    dev_qfn = DeviceThermalResult(
        refdes="U1",
        layer="Top",
        power_w=2.0,
        board_temp_c=52.0,
        junction_temp_c=74.5,
        tj_max_c=125.0,
        margin_c=50.5,
        over_temp=False,
        heat_to_board_w=1.88,
        heat_to_top_w=0.12,
        heat_to_board_ratio=0.94,
        model_kind="2r",
        network_topology="epad_leads",
        case_top_temp_c=71.2,
        heat_to_epad_w=1.56,
        heat_to_leads_w=0.32,
        psi_jt_implied_c_per_w=1.65,
        psi_jb_implied_c_per_w=11.25,
        psi_jt_spec_c_per_w=2.0,
        psi_jb_spec_c_per_w=12.0,
        energy_balance_rel_err=1e-5,
    )
    dev_bga = DeviceThermalResult(
        refdes="U2",
        layer="Top",
        power_w=3.0,
        board_temp_c=58.0,
        junction_temp_c=84.0,
        tj_max_c=105.0,
        margin_c=21.0,
        over_temp=False,
        heat_to_board_w=2.70,
        heat_to_top_w=0.30,
        heat_to_board_ratio=0.90,
        model_kind="2r",
        network_topology="bga",
        case_top_temp_c=79.5,
        heat_to_balls_inner_w=1.85,
        heat_to_balls_outer_w=0.85,
        psi_jt_implied_c_per_w=1.50,
        psi_jb_implied_c_per_w=8.67,
    )
    dev_soic = DeviceThermalResult(
        refdes="U3",
        layer="Top",
        power_w=0.5,
        board_temp_c=40.0,
        junction_temp_c=61.0,
        tj_max_c=125.0,
        margin_c=64.0,
        over_temp=False,
        heat_to_board_w=0.42,
        heat_to_top_w=0.08,
        heat_to_board_ratio=0.84,
        model_kind="2r",
        network_topology="leaded",
        case_top_temp_c=58.5,
        heat_to_leads_w=0.42,
        psi_jt_implied_c_per_w=5.0,
        psi_jb_implied_c_per_w=42.0,
    )

    ir_stub = SimpleNamespace(
        dx_mm=1.0,
        dy_mm=1.0,
        solver_used="direct",
        max_ir_drop_v=0.01,
        sink_avg_ir_drop_v=0.008,
        effective_resistance_ohm=0.01,
        joule_power_w=0.01,
        peak_current_density_a_per_mm2=2.0,
        max_current_density_a_per_mm2=2.0,
        active_cell_count=4,
        island_count=1,
        island_cell_count=4,
        reference_voltage_v=5.0,
        total_current_a=1.0,
        total_joule_power_w=0.01,
        hotspots=[],
        skipped_sinks=[],
        layer_names=("Top",),
        x_coords_mm=np.array([0.0, 1.0]),
        y_coords_mm=np.array([0.0, 1.0]),
        voltage_v=np.full((1, 2, 2), 5.0),
        current_density_a_per_mm2=np.zeros((1, 2, 2)),
        active_mask=np.ones((1, 2, 2), dtype=bool),
        balance=None,
        residual_norm=0.0,
    )
    via_stub = SimpleNamespace(
        passed=True,
        total_vias=0,
        overloaded_count=0,
        warning_count=0,
        max_utilization=0.0,
        top_overloaded=[],
        via_results=[],
    )
    bundle = SimpleNamespace(
        board=SimpleNamespace(name="demo_multinode", parse_warnings=[], stackup_preset=None),
        target_net="VCC",
        source_refs=("J1",),
        sink_refs=("U1",),
        voltage_v=5.0,
        precheck={},
        ir_result=ir_stub,
        via_report=via_stub,
        coupled_result=SimpleNamespace(
            converged=True,
            iterations=2,
            peak_temp_c=84.0,
            peak_temp_rise_c=59.0,
            thermal_runaway_risk=False,
            ambient_temp_c=25.0,
            device_power_w=5.5,
            joule_power_w=0.01,
            total_power_w=5.51,
            final_ir_result=ir_stub,
            thermal_result=SimpleNamespace(
                hotspots=[],
                device_results=[dev_qfn, dev_bga, dev_soic],
                layer_names=("Top",),
                x_coords_mm=np.array([0.0, 1.0]),
                y_coords_mm=np.array([0.0, 1.0]),
                temperature_c=np.full((1, 2, 2), 40.0),
                temp_rise_c=np.full((1, 2, 2), 15.0),
                boundary_converged=True,
                heat_balance_error_w=0.0,
                ground_joule_power_w=0.0,
                ambient_heat_w=5.51,
                clamp_heat_w=(0.0,),
            ),
            dc_result=ir_stub,
            via_report=via_stub,
        ),
        return_path_report=None,
        impedance_report=None,
        comparison=None,
        loop_ir_result=None,
        roi_result=None,
        safe_current_envelope=None,
    )

    summary = bundle_to_compact_dict(bundle)
    juncs = {d["refdes"]: d for d in summary["electro_thermal"]["device_junctions"]}
    assert juncs["U1"]["network_topology"] == "epad_leads"
    assert juncs["U1"]["case_top_temp_c"] == pytest.approx(71.2)
    assert juncs["U1"]["heat_to_epad_w"] == pytest.approx(1.56)
    assert juncs["U1"]["heat_to_leads_w"] == pytest.approx(0.32)
    assert juncs["U1"]["psi_jt_implied_c_per_w"] == pytest.approx(1.65)
    assert juncs["U2"]["network_topology"] == "bga"
    assert juncs["U2"]["heat_to_balls_inner_w"] == pytest.approx(1.85)
    assert juncs["U2"]["heat_to_balls_outer_w"] == pytest.approx(0.85)
    assert juncs["U3"]["network_topology"] == "leaded"
    assert juncs["U3"]["heat_to_leads_w"] == pytest.approx(0.42)

    report_data = build_html_report_data(bundle)
    assert len(report_data.device_junctions) == 3
    html_out = render_interactive_html_report(report_data)
    for token in (
        "epad_leads",
        "bga",
        "leaded",
        "71.2",
        "EPAD 1.56W",
        "引脚 0.32W",
        "内球 1.85W",
        "外球 0.85W",
        "1.65",
        "11.25",
    ):
        assert token in html_out

    desc = describe_device_junction(
        refdes="U1",
        layer="Top",
        power_w=2.0,
        board_temp_c=52.0,
        junction_temp_c=74.5,
        tj_max_c=125.0,
        margin_c=50.5,
        heat_to_board_ratio=0.94,
        network_topology="epad_leads",
        case_top_temp_c=71.2,
        heat_to_epad_w=1.56,
        heat_to_leads_w=0.32,
        psi_jt_implied_c_per_w=1.65,
        psi_jb_implied_c_per_w=11.25,
    )
    assert desc["network_topology"] == "epad_leads"
    assert desc["case_top_temp_c"] == pytest.approx(71.2)
    assert desc["heat_to_epad_w"] == pytest.approx(1.56)
    assert desc["psi_jt_implied_c_per_w"] == pytest.approx(1.65)
    assert "epad_leads" in desc["explanation"]
    assert "71.2" in desc["explanation"]
    assert "EPAD 1.56 W" in desc["explanation"]
    assert "ΨJT=1.65 K/W" in desc["explanation"]
