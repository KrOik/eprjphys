"""Thermal 1D fin/z-series, cut-cell cooling, discrete cosine spreading, multi-RHS
reciprocity, and operator cache invariants."""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import shapely
from scipy.sparse.linalg import spsolve

from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    ThermalEnvironmentIntent,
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
    ThermalEdgeClamp,
    TraceSegment,
    Via,
)
from eprjphys.core.units import oz_to_m
from eprjphys.orchestration.analysis import run_board_analysis
from eprjphys.server import thermal_study as study
from eprjphys.server.bridge.analysis import (
    _build_analysis_cache_key,
    _canonical_thermal_cache_context,
)
from eprjphys.server.bridge.findings import _build_findings_list
from eprjphys.server.thermal_study import clear_thermal_study_cache, thermal_trial
from eprjphys.solvers.field_verification import verify_thermal_grid
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_thermal_copper_fill,
    extract_device_heat_sources_from_board,
    solve_coupled_electro_thermal_from_board,
    solve_thermal_25d,
    solve_transient_thermal_25d,
)
from eprjphys.solvers.thermal_linear import GridFactor
from eprjphys.solvers.thermal_runtime import ThermalCache, prolong_temperature
from helpers.board_builders import _make_board_with_ic_footprints

pytestmark = pytest.mark.analytical


# ===========================================================================
# Source: test_thermal_unified_and_fixes.py
# ===========================================================================

T_1OZ = oz_to_m(1.0)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return tuple(shapely.box(x0, y0, x1, y1).exterior.coords)


def test_cut_cell_secondary_island_has_vertical_and_surface_cooling() -> None:
    """Secondary cut-cell copper island cools directly via g_z and surface convection."""
    board = BoardGeometry(
        "split_cell_island",
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, thermal_k_z_w_per_mk=0.3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        polygons=[
            # Two disjoint copper islands inside the middle cell x in [1, 2]
            CopperPolygon("GND", "TopLayer", _rect(0.0, 0.0, 1.45, 2.0)),
            CopperPolygon("ISLAND", "TopLayer", _rect(1.55, 0.0, 2.0, 2.0)),
            CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 2.0, 2.0)),
        ],
    )
    xs = np.array([0.5, 1.5], dtype=np.float64)
    ys = np.array([1.0], dtype=np.float64)
    fill = compute_board_thermal_copper_fill(board, ("TopLayer", "BottomLayer"), xs, ys, 1.0, 2.0)
    hs = HeatSourceSpec(
        name="U_ISL",
        layer="TopLayer",
        region=shapely.box(1.60, 0.2, 1.95, 1.8),
        power_w=0.2,
        theta_jb_c_per_w=10.0,
    )
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=25.0,
        h_conv_bottom_w_per_m2k=25.0,
        include_radiation=False,
    )
    model = CachedThermalModel.from_specs(
        [
            ThermalLayerSpec("TopLayer", T_1OZ, fill[0], z_mm=0.0),
            ThermalLayerSpec("BottomLayer", T_1OZ, fill[1], z_mm=1.5),
        ],
        xs,
        ys,
        1.0,
        2.0,
        heat_sources=[hs],
        materials=mats,
    )
    assert model.n_total > 4, "Expected secondary cut-cell node for disconnected island"
    res = model.solve_with_joule()
    assert abs(res.heat_balance_error_w) < 1e-8
    # Bottom plane under the secondary island must warm up via through-plane g_z
    assert float(res.temperature_c[1, 0, 1]) > 25.05

    # Increasing top h_conv directly cools the secondary island node
    mats_fast = ThermalMaterialProps(
        h_conv_top_w_per_m2k=200.0,
        h_conv_bottom_w_per_m2k=25.0,
        include_radiation=False,
    )
    res_fast = solve_thermal_25d(
        [
            ThermalLayerSpec("TopLayer", T_1OZ, fill[0], z_mm=0.0),
            ThermalLayerSpec("BottomLayer", T_1OZ, fill[1], z_mm=1.5),
        ],
        xs,
        ys,
        1.0,
        2.0,
        heat_sources=[hs],
        materials=mats_fast,
    )
    assert res_fast.device_results[0].board_temp_c < res.device_results[0].board_temp_c
    assert abs(res_fast.heat_balance_error_w) < 1e-8


def test_h_conv_edge_honors_forced_overrides_and_conserves_heat() -> None:
    """Edge rim convection uses active forced h_conv overrides and conserves global energy."""
    xs = np.arange(4, dtype=np.float64) + 0.5
    edge = np.zeros((4, 4), dtype=np.float64)
    edge[:, [0, -1]] += 1.0e-3
    edge[[0, -1], :] += 1.0e-3
    q = np.full((1, 4, 4), 0.02, dtype=np.float64)  # 0.32 W total

    res_low = solve_thermal_25d(
        [ThermalLayerSpec("TopLayer", T_1OZ, 1.0)],
        xs,
        xs,
        1.0,
        1.0,
        joule_power_map_w=q,
        edge_perimeter_m=edge,
        default_board_thickness_mm=3.2,
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=2.0,
            h_conv_bottom_w_per_m2k=2.0,
            airflow_m_per_s=2.0,
            small_board_convection=True,
            forced_h_conv_top_override_w_per_m2k=5.0,
            forced_h_conv_bottom_override_w_per_m2k=5.0,
            include_radiation=False,
        ),
    )
    res_high = solve_thermal_25d(
        [ThermalLayerSpec("TopLayer", T_1OZ, 1.0)],
        xs,
        xs,
        1.0,
        1.0,
        joule_power_map_w=q,
        edge_perimeter_m=edge,
        default_board_thickness_mm=3.2,
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=2.0,
            h_conv_bottom_w_per_m2k=2.0,
            airflow_m_per_s=2.0,
            small_board_convection=True,
            forced_h_conv_top_override_w_per_m2k=120.0,
            forced_h_conv_bottom_override_w_per_m2k=120.0,
            include_radiation=False,
        ),
    )
    assert abs(res_low.heat_balance_error_w) < 1e-8
    assert abs(res_high.heat_balance_error_w) < 1e-8
    assert res_high.peak_temp_rise_c < res_low.peak_temp_rise_c * 0.1


def test_analytical_1d_z_series_and_1d_convective_fin() -> None:
    """Validate 1D through-plane z-resistance and 1D lateral convective fin against closed form."""
    # (A) 1D z-series across 2 copper layers separated by 1.5 mm FR-4 (k_z = 0.3 W/mK)
    xs = np.arange(4, dtype=np.float64) + 0.5
    area_m2 = 16.0e-6
    p_w = 0.16
    q_top = np.zeros((2, 4, 4), dtype=np.float64)
    q_top[0, :, :] = p_w / 16.0
    t_diel_m = 1.5e-3
    k_cu = 385.0
    k_z = 0.3
    h_bot = 20.0
    res_z = solve_thermal_25d(
        [
            ThermalLayerSpec("Top", T_1OZ, 1.0, z_mm=0.0),
            ThermalLayerSpec("Bot", T_1OZ, 1.0, z_mm=1.5 + T_1OZ * 1e3),
        ],
        xs,
        xs,
        1.0,
        1.0,
        joule_power_map_w=q_top,
        materials=ThermalMaterialProps(
            k_cu_w_per_mk=k_cu,
            k_fr4_z_w_per_mk=k_z,
            h_conv_top_w_per_m2k=1e-9,
            h_conv_bottom_w_per_m2k=h_bot,
            include_radiation=False,
        ),
    )
    dt_bot_exact = p_w / (h_bot * area_m2)
    r_z_exact = (T_1OZ / k_cu + t_diel_m / k_z) / area_m2
    dt_gap_exact = p_w * r_z_exact
    assert float(np.mean(res_z.temperature_c[1]) - 25.0) == pytest.approx(dt_bot_exact, rel=1e-3)
    assert float(np.mean(res_z.temperature_c[0] - res_z.temperature_c[1])) == pytest.approx(
        dt_gap_exact, rel=5e-3
    )
    assert abs(res_z.heat_balance_error_w) < 1e-8

    # (B) 1D lateral convective fin: L = 40 mm, dx = 0.5 mm, adiabatic bottom, uniform h_top
    dx = 0.5
    nx = 80
    l_m = nx * dx * 1e-3
    x_fin = (np.arange(nx, dtype=np.float64) + 0.5) * dx
    y_fin = np.array([0.5], dtype=np.float64)
    h_top = 40.0
    t_board_mm = 1.6
    q_fin = np.zeros((1, 1, nx), dtype=np.float64)
    q_fin[0, 0, 0] = 0.05
    res_fin = solve_thermal_25d(
        [ThermalLayerSpec("Top", T_1OZ, 1.0)],
        x_fin,
        y_fin,
        dx,
        1.0,
        joule_power_map_w=q_fin,
        default_board_thickness_mm=t_board_mm,
        materials=ThermalMaterialProps(
            k_cu_w_per_mk=k_cu,
            k_fr4_xy_w_per_mk=0.8,
            h_conv_top_w_per_m2k=h_top,
            h_conv_bottom_w_per_m2k=1e-9,
            include_radiation=False,
        ),
    )
    kt_eff = k_cu * T_1OZ + 0.8 * (t_board_mm * 1e-3)
    m = math.sqrt(h_top / kt_eff)
    dt_num = res_fin.temperature_c[0, 0, :] - 25.0
    x_m = x_fin * 1e-3
    x_ref_m = x_m[2]
    ratio_exact = np.cosh(m * (l_m - x_m[2:])) / math.cosh(m * (l_m - x_ref_m))
    ratio_num = dt_num[2:] / dt_num[2]
    np.testing.assert_allclose(ratio_num, ratio_exact, rtol=1.5e-2)
    assert abs(res_fin.heat_balance_error_w) < 1e-8


def test_transient_backward_euler_heating_and_cooling_monotonicity() -> None:
    """Backward-Euler transient thermal FVM rises monotonically to steady state and cools
    cleanly."""
    xs = np.arange(10, dtype=np.float64) + 0.5
    layers = [ThermalLayerSpec("TopLayer", T_1OZ, 0.5)]
    hs = [
        HeatSourceSpec(
            "U1", "TopLayer", (5.0, 5.0, 3.0, 3.0), 0.3, theta_jb_c_per_w=12.0, theta_jc_c_per_w=8.0
        )
    ]
    mats = ThermalMaterialProps(include_radiation=True)

    steady = solve_thermal_25d(
        layers, xs, xs, 1.0, 1.0, heat_sources=hs, materials=mats, rad_max_iter=20
    )
    tr_heat = solve_transient_thermal_25d(
        layers,
        xs,
        xs,
        1.0,
        1.0,
        time_points_s=[0.0, 0.5, 2.0, 10.0, 60.0, 300.0, 1200.0, 3600.0],
        heat_sources=hs,
        materials=mats,
        junction_capacitance_j_per_k=0.05,
        rad_max_iter=15,
    )
    assert tr_heat.total_heat_capacity_j_per_k > 0.0
    assert np.all(np.diff(tr_heat.peak_temp_c) > 0.0)
    assert np.all(np.diff(tr_heat.device_junction_temps_c["U1"]) > 0.0)
    assert tr_heat.peak_temp_c[-1] == pytest.approx(steady.peak_temp_c, rel=5e-3)

    # Step cooling from elevated initial temperature with power_scale=0.0
    tr_cool = solve_transient_thermal_25d(
        layers,
        xs,
        xs,
        1.0,
        1.0,
        duration_s=120.0,
        n_steps=8,
        heat_sources=hs,
        power_scale=0.0,
        initial_temp_c=85.0,
        initial_junction_temp_c=95.0,
        materials=mats,
    )
    assert np.all(np.diff(tr_cool.peak_temp_c) < 0.0)
    assert tr_cool.peak_temp_c[-1] < 85.0


def test_multirail_coupled_joule_and_verify_thermal_grid() -> None:
    """extra_rail_currents_a couples secondary DC rail Joule heat; verify_thermal_grid
    certifies h vs h/2."""
    board = BoardGeometry(
        name="multirail_and_grid_check",
        outline=BoardOutline(_rect(0.0, 0.0, 20.0, 16.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        nets={
            "VDD": NetInfo("VDD", is_power=True),
            "AUX": NetInfo("AUX", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
        },
        polygons=[CopperPolygon("GND", "BottomLayer", _rect(0.5, 0.5, 19.5, 15.5))],
        traces=[
            TraceSegment("VDD", "TopLayer", (2.0, 5.0), (18.0, 5.0), width_mm=0.6),
            TraceSegment("AUX", "TopLayer", (2.0, 7.0), (18.0, 7.0), width_mm=0.5),
        ],
        vias=[Via("GND", 10.0, 11.0, 0.3, 0.6, "TopLayer", "BottomLayer")],
        pads=[
            Pad("J1", "1", "VDD", "TopLayer", 2.0, 5.0, 1.2, 1.2),
            Pad("U1", "1", "VDD", "TopLayer", 18.0, 5.0, 1.2, 1.2),
            Pad("J1", "2", "AUX", "TopLayer", 2.0, 7.0, 1.2, 1.2),
            Pad("U2", "1", "AUX", "TopLayer", 18.0, 7.0, 1.2, 1.2),
            Pad("U3", "EP", "GND", "TopLayer", 10.0, 11.0, 3.0, 3.0),
        ],
        components=[
            Component("U3", "c_u3", "TopLayer", 10.0, 11.0, footprint="QFN-16_4x4mm_EP"),
        ],
    )
    intent = PowerIntent(
        rails=[
            PowerRailIntent("VDD", 3.3, 2.0, source_refs=["J1"], load_refs=["U1"], confirmed=True),
            PowerRailIntent("AUX", 5.0, 3.5, source_refs=["J1"], load_refs=["U2"], confirmed=True),
        ],
        devices=[DevicePowerIntent("U3", dissipation_w=0.6, confirmed=True)],
    )

    single = solve_coupled_electro_thermal_from_board(
        board, "VDD", intent=intent, dx_mm=1.0, dy_mm=1.0
    )
    multi = solve_coupled_electro_thermal_from_board(
        board,
        "VDD",
        intent=intent,
        extra_rail_currents_a={"AUX": 3.5},
        dx_mm=1.0,
        dy_mm=1.0,
    )
    assert single.converged and multi.converged
    assert "AUX" in multi.extra_rail_ir_results
    assert multi.peak_temp_c > single.peak_temp_c + 1.5
    assert multi.final_ir_result.max_ir_drop_v > single.final_ir_result.max_ir_drop_v
    assert abs(multi.thermal_result.heat_balance_error_w) < 1e-6

    grid_cmp = verify_thermal_grid(
        board,
        intent=intent,
        dx_mm=1.0,
        relative_tolerance=0.10,
        abs_tol_c=1.0,
    )
    assert grid_cmp.fine is not None
    assert not grid_cmp.issues
    assert grid_cmp.temp_stable is True


def test_extract_device_heat_sources_honors_v1_and_v6_guardrails() -> None:
    """V1 theta_ja-only parts stay surface/pad-heat-only; V6 operating Tj_max overrides
    generic 125/150C."""
    board = BoardGeometry(
        name="v1_v6_guardrails",
        outline=BoardOutline(_rect(0.0, 0.0, 30.0, 20.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        components=[
            # V1 in thermal_evidence_db.json: AD8317ACPZ-R7 publishes theta_ja only -> no
            # fabricated 2R
            Component(
                refdes="U_V1",
                component_id="c1",
                layer="TopLayer",
                x_mm=8.0,
                y_mm=10.0,
                footprint="LFCSP-8_L3.0-W2.0-EP",
                value="AD8317ACPZ-R7",
            ),
            # V6 in thermal_ratings: STM32F103C8T6 grade 6 has operating Tj_max = 105 C (< 150
            # C abs max)
            Component(
                refdes="U_V6",
                component_id="c2",
                layer="TopLayer",
                x_mm=20.0,
                y_mm=10.0,
                footprint="LQFP-48_L7.0-W7.0-P0.50",
                value="STM32F103C8T6",
            ),
        ],
        pads=[
            Pad("U_V1", "EP", "GND", "TopLayer", 8.0, 10.0, 1.5, 1.5),
            Pad("U_V6", "1", "VDD", "TopLayer", 20.0, 10.0, 2.0, 2.0),
        ],
    )
    sources = {
        hs.name: hs
        for hs in extract_device_heat_sources_from_board(
            board, device_powers={"U_V1": 0.4, "U_V6": 0.3}
        )
    }
    assert sources["U_V1"].theta_jb_c_per_w is None, "V1 must not fabricate a 2R split"
    assert sources["U_V6"].tj_max_c == pytest.approx(105.0)


def test_shared_thermal_env_roundtrip_and_4layer_all_layers(tmp_path: Path) -> None:
    """PowerIntent.thermal_env roundtrips via YAML, cools both pipelines, and all_layers
    returns 4 layers."""
    clear_thermal_study_cache()
    board = BoardGeometry(
        name="unified_4l",
        outline=BoardOutline(_rect(0.0, 0.0, 24.0, 20.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("PP1", 1, "dielectric", 0.2e-3),
            StackupLayer("Inner1", 2, "copper", T_1OZ),
            StackupLayer("Core", 3, "dielectric", 1.1e-3),
            StackupLayer("Inner2", 4, "copper", T_1OZ),
            StackupLayer("PP2", 5, "dielectric", 0.2e-3),
            StackupLayer("BottomLayer", 6, "copper", T_1OZ),
        ],
        nets={"VDD": NetInfo("VDD", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon("GND", "Inner1", _rect(1.0, 1.0, 23.0, 19.0)),
            CopperPolygon("GND", "BottomLayer", _rect(1.0, 1.0, 23.0, 19.0)),
        ],
        traces=[TraceSegment("VDD", "TopLayer", (3.0, 10.0), (15.0, 10.0), width_mm=1.0)],
        pads=[
            Pad("J1", "1", "VDD", "TopLayer", 3.0, 10.0, 1.5, 1.5),
            Pad("U1", "1", "VDD", "TopLayer", 15.0, 10.0, 1.5, 1.5),
            Pad("U1", "EP", "GND", "TopLayer", 15.0, 10.0, 2.5, 2.5),
        ],
        components=[
            Component("U1", "c_u1", "TopLayer", 15.0, 10.0, footprint="QFN-16_L4.0-W4.0-EP"),
        ],
    )

    intent_forced = PowerIntent(
        ambient_temp_c=25.0,
        thermal_env=ThermalEnvironmentIntent(
            convection="forced",
            airflow_m_per_s=4.0,
            airflow_side="both",
            radiation=True,
            emissivity=0.88,
            edge_cooling=True,
        ),
        rails=[
            PowerRailIntent("VDD", 3.3, 1.5, source_refs=["J1"], load_refs=["U1"], confirmed=True)
        ],
        devices=[
            DevicePowerIntent(
                "U1",
                dissipation_w=1.8,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=12.0,
                theta_jc_c_per_w=4.0,
                tj_max_c=125.0,
                confirmed=True,
            )
        ],
    )
    yaml_path = tmp_path / "thermal_env_intent.yaml"
    dump_power_intent(intent_forced, yaml_path)
    reloaded = load_power_intent(yaml_path)
    assert reloaded.thermal_env is not None
    assert reloaded.thermal_env.convection == "forced"
    assert reloaded.thermal_env.airflow_m_per_s == pytest.approx(4.0)

    intent_still = PowerIntent(
        ambient_temp_c=25.0,
        rails=intent_forced.rails,
        devices=intent_forced.devices,
    )
    et_still = solve_coupled_electro_thermal_from_board(
        board, "VDD", intent=intent_still, dx_mm=1.0
    )
    et_forced = solve_coupled_electro_thermal_from_board(board, "VDD", intent=reloaded, dx_mm=1.0)
    assert et_forced.peak_temp_c < et_still.peak_temp_c - 5.0

    # Thermal workbench: all_layers=False -> 2 outer layers; all_layers=True -> all 4 copper layers
    def disc_fn(pitch):
        return BoardDiscretization(board, pitch, max_grid_cells=200_000)

    dev_req = [{"refdes": "U1", "package_family": "QFN-4x4-EP", "dissipation_w": 1.8}]
    outer_only = thermal_trial(board, {"dx_mm": 1.0, "devices": dev_req}, disc_fn)
    all_four = thermal_trial(board, {"dx_mm": 1.0, "all_layers": True, "devices": dev_req}, disc_fn)
    assert len(outer_only["fields"]) == 2
    assert [f["layer"] for f in all_four["fields"]] == [
        "TopLayer",
        "Inner1",
        "Inner2",
        "BottomLayer",
    ]


def test_cache_key_invalidation_and_phy_device_tj_finding() -> None:
    """2R / heatsink / thermal_env edits invalidate _build_analysis_cache_key; over-temp
    emits PHY_DEVICE_TJ."""
    base_intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U1",
                dissipation_w=2.5,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=12.0,
                theta_jc_c_per_w=4.0,
                tj_max_c=125.0,
            )
        ]
    )
    sink_intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U1",
                dissipation_w=2.5,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=12.0,
                theta_jc_c_per_w=4.0,
                heatsink_rth_c_per_w=8.0,
                tj_max_c=125.0,
            )
        ]
    )

    def _key(intent: PowerIntent, overrides=None, req_env=None) -> str:
        ctx = _canonical_thermal_cache_context(
            intent,
            device_thermal_overrides=overrides,
            request_thermal_env=req_env,
        )
        return _build_analysis_cache_key(
            geometry_hash="abc123",
            target_net="VDD",
            srcs=["J1"],
            snks=["U1"],
            explicit_sinks=True,
            voltage_v=3.3,
            current_a=2.0,
            dx_mm=0.5,
            coupled=True,
            skip_return_path=True,
            ambient_temp_c=25.0,
            device_powers_w={"U1": 2.5},
            thermal_context=ctx,
        )

    k_base = _key(base_intent)
    k_sink = _key(sink_intent)
    k_ui_ov = _key(base_intent, overrides={"U1": {"heatsink_rth_c_per_w": 8.0}})
    k_airflow = _key(base_intent, req_env={"convection": "forced", "airflow_m_per_s": 3.0})
    assert len({k_base, k_sink, k_ui_ov, k_airflow}) == 4

    # Verify PHY_DEVICE_TJ finding emission when junction exceeds Tj_max
    board = BoardGeometry(
        name="tj_over_board",
        outline=BoardOutline(_rect(0.0, 0.0, 20.0, 16.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        traces=[TraceSegment("VDD", "TopLayer", (2.0, 8.0), (14.0, 8.0), width_mm=1.0)],
        pads=[
            Pad("J1", "1", "VDD", "TopLayer", 2.0, 8.0, 1.5, 1.5),
            Pad("U1", "1", "VDD", "TopLayer", 14.0, 8.0, 1.5, 1.5),
        ],
        components=[Component("U1", "c_u1", "TopLayer", 14.0, 8.0, footprint="SOT-23-5")],
    )
    hot_intent = PowerIntent(
        rails=[
            PowerRailIntent("VDD", 3.3, 0.5, source_refs=["J1"], load_refs=["U1"], confirmed=True)
        ],
        devices=[
            DevicePowerIntent(
                "U1",
                dissipation_w=1.8,
                package_family="SOT-23-5",
                theta_jb_c_per_w=55.0,
                theta_jc_c_per_w=90.0,
                tj_max_c=125.0,
                confirmed=True,
            )
        ],
    )
    coupled_res = solve_coupled_electro_thermal_from_board(
        board, "VDD", intent=hot_intent, dx_mm=1.0
    )
    assert coupled_res.thermal_result.device_results[0].over_temp is True
    findings = _build_findings_list(
        target_net="VDD",
        voltage_v=3.3,
        ambient_temp_c=25.0,
        hotspots=[],
        vias=[],
        splits=[],
        coupled_res=coupled_res,
        board=board,
    )
    tj_findings = [f for f in findings if f.get("rule_code") == "PHY_DEVICE_TJ"]
    assert len(tj_findings) == 1
    assert tj_findings[0]["refdes"] == "U1"
    assert tj_findings[0]["severity_level"] == "error"
    assert tj_findings[0]["measured"] > tj_findings[0]["limit"]


def test_review_fix_device_overrides_v3_v6_and_inner_transient() -> None:
    """Fixes for overrides precedence/pad_flux, V3/V6 guardrails, and inner-layer transient init."""
    board = BoardGeometry(
        name="fixes_guardrails",
        outline=BoardOutline(_rect(0.0, 0.0, 30.0, 20.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("PP1", 1, "dielectric", 0.2e-3),
            StackupLayer("Inner1", 2, "copper", T_1OZ),
            StackupLayer("Core", 3, "dielectric", 1.1e-3),
            StackupLayer("BottomLayer", 4, "copper", T_1OZ),
        ],
        nets={"VDD": NetInfo("VDD", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        polygons=[
            # Disjoint copper islands on Inner1 inside cell x=[4, 5], y=[4, 6]
            CopperPolygon("GND", "Inner1", _rect(0.0, 0.0, 4.4, 8.0)),
            CopperPolygon("ISLAND", "Inner1", _rect(4.6, 0.0, 8.0, 8.0)),
            CopperPolygon("GND", "BottomLayer", _rect(0.0, 0.0, 30.0, 20.0)),
        ],
        traces=[TraceSegment("VDD", "TopLayer", (2.0, 14.0), (14.0, 14.0), width_mm=1.0)],
        pads=[
            Pad("J1", "1", "VDD", "TopLayer", 2.0, 14.0, 1.5, 1.5),
            Pad("U1", "1", "VDD", "TopLayer", 14.0, 14.0, 1.5, 1.5),
            Pad("F1", "1", "VDD", "TopLayer", 20.0, 14.0, 0.8, 0.8),
            Pad("U_V6", "1", "VDD", "TopLayer", 25.0, 14.0, 1.5, 1.5),
        ],
        components=[
            Component("U1", "c1", "TopLayer", 14.0, 14.0, footprint="QFN-16_L4.0-W4.0-EP"),
            Component(
                "F1",
                "c2",
                "TopLayer",
                20.0,
                14.0,
                footprint="FUSE-1206",
                value="0466002.NRHF",
            ),
            Component(
                "U_V6",
                "c3",
                "TopLayer",
                25.0,
                14.0,
                footprint="LQFP-48_L7.0-W7.0-P0.50",
                value="STM32F103C8T6",
            ),
        ],
    )

    # 1. device_thermal_overrides dissipation_w & pad_heat_only win over device_powers_w fallback
    base_intent = PowerIntent(
        rails=[
            PowerRailIntent("VDD", 3.3, 0.5, source_refs=["J1"], load_refs=["U1"], confirmed=True)
        ],
        devices=[
            DevicePowerIntent("U1", dissipation_w=1.5, package_family="QFN-4x4-EP", confirmed=True)
        ],
    )
    bundle = run_board_analysis(
        board,
        net="VDD",
        intent=base_intent,
        device_powers_w={"U1": 1.5},
        device_thermal_overrides={"U1": {"dissipation_w": 0.4, "pad_heat_only": True}},
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    assert bundle.coupled_result is not None
    u1_res = bundle.coupled_result.thermal_result.device_results[0]
    assert u1_res.power_w == pytest.approx(0.4)
    assert u1_res.model_kind == "surface"

    # 2. V3 passive blocks 2R/tj_max even with explicit package_family; V6 caps tj_max at 105 C
    guard_intent = PowerIntent(
        devices=[
            DevicePowerIntent("F1", dissipation_w=0.5, package_family="QFN-4x4-EP", tj_max_c=150.0),
            DevicePowerIntent("U_V6", dissipation_w=0.3, tj_max_c=200.0),
        ]
    )
    by_name = {
        hs.name: hs for hs in extract_device_heat_sources_from_board(board, intent=guard_intent)
    }
    assert by_name["F1"].theta_jb_c_per_w is None
    assert by_name["F1"].tj_max_c is None
    assert by_name["U_V6"].tj_max_c == pytest.approx(105.0)

    # 3. Inner-layer secondary cut-cell foil nodes initialize at initial_temp_c in solve_transient
    xs = np.arange(8, dtype=np.float64) + 0.5
    ys = np.arange(8, dtype=np.float64) + 0.5
    fill = compute_board_thermal_copper_fill(
        board, ("TopLayer", "Inner1", "BottomLayer"), xs, ys, 1.0, 1.0
    )
    model = CachedThermalModel.from_specs(
        [
            ThermalLayerSpec("TopLayer", T_1OZ, fill[0], z_mm=0.0),
            ThermalLayerSpec("Inner1", T_1OZ, fill[1], z_mm=0.2),
            ThermalLayerSpec("BottomLayer", T_1OZ, fill[2], z_mm=1.3),
        ],
        xs,
        ys,
        1.0,
        1.0,
        heat_sources=[
            HeatSourceSpec("U_IN", "Inner1", shapely.box(4.7, 1.0, 7.5, 7.0), power_w=0.5)
        ],
    )
    assert len(model.sec_all_nodes) >= 1
    tr_cool = model.solve_transient(
        duration_s=10.0,
        n_steps=4,
        power_scale=0.0,
        initial_temp_c=85.0,
    )
    assert tr_cool.peak_temp_c[0] == pytest.approx(85.0)
    assert np.all(np.diff(tr_cool.peak_temp_c) < 0.0)
    assert float(np.max(tr_cool.final_result.temperature_c)) < 85.0
    assert float(np.min(tr_cool.final_result.temperature_c)) > 25.0


def test_zero_drill_via_ambient_validation_nonsquare_grid_and_electro_thermal_guards() -> None:
    """Regression tests for zero-drill via NaN guard, non-square shared lattice, ambient
    bounds, and 2D electro-thermal guards."""
    from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
    from eprjphys.solvers.thermal_25d import (
        ThermalViaSpec,
        extract_board_thermal_vias,
        ipc2152_natural_convection_h,
        linearized_radiation_h,
    )

    # 1. Zero-drill thermal via must not poison matrix with NaN
    xs = np.arange(4, dtype=np.float64) + 0.5
    layers = [
        ThermalLayerSpec("TopLayer", T_1OZ, 1.0, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", T_1OZ, 1.0, z_mm=1.6),
    ]
    bad_via = ThermalViaSpec(2.0, 2.0, 0.0, "TopLayer", "BottomLayer")
    res_via = solve_thermal_25d(
        layers,
        xs,
        xs,
        1.0,
        1.0,
        thermal_vias=[bad_via],
        joule_power_map_w=np.full((2, 4, 4), 1e-3),
    )
    assert np.all(np.isfinite(res_via.temperature_c))
    assert abs(res_via.heat_balance_error_w) < 1e-8

    board_v = BoardGeometry(
        "zero_drill_board",
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        vias=[Via("GND", 2.0, 2.0, 0.0, 0.6, "TopLayer", "BottomLayer")],
    )
    assert extract_board_thermal_vias(board_v) == []

    # 2. Ambient temperature validation <= -273.15 C / NaN
    for bad_amb in (-273.15, -300.0, math.nan):
        with pytest.raises(ValueError, match="ambient_temp_c"):
            CachedThermalModel.from_specs(layers, xs, xs, 1.0, 1.0, ambient_temp_c=bad_amb)
        with pytest.raises(ValueError, match="ambient_temp_c"):
            linearized_radiation_h(25.0, bad_amb, 0.85)
        with pytest.raises(ValueError, match="ambient_temp_c"):
            ipc2152_natural_convection_h(10.0, 0.01, ambient_temp_c=bad_amb)

    # 3. Non-square grid with shared BoardDiscretization(use_cut_cells=False)
    board_ns = BoardGeometry(
        name="nonsquare_shared",
        outline=BoardOutline(_rect(0.0, 0.0, 16.0, 12.0)),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", T_1OZ),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 2, "copper", T_1OZ),
        ],
        nets={"VDD": NetInfo("VDD", is_power=True)},
        traces=[TraceSegment("VDD", "TopLayer", (2.0, 6.0), (14.0, 6.0), width_mm=1.2)],
        pads=[
            Pad("J1", "1", "VDD", "TopLayer", 2.0, 6.0, 1.5, 1.5),
            Pad("U1", "1", "VDD", "TopLayer", 14.0, 6.0, 1.5, 1.5),
        ],
    )
    disc = BoardDiscretization(board_ns, dx_mm=1.0, use_cut_cells=False)
    coupled_shared = solve_coupled_electro_thermal_from_board(
        board_ns,
        "VDD",
        source_refs=["J1"],
        sink_refs=["U1"],
        total_current_a=1.0,
        discretization=disc,
        dx_mm=1.0,
        dy_mm=1.0,
    )
    assert coupled_shared.converged
    coupled_ns = solve_coupled_electro_thermal_from_board(
        board_ns,
        "VDD",
        source_refs=["J1"],
        sink_refs=["U1"],
        total_current_a=1.0,
        dx_mm=1.0,
        dy_mm=2.0,
    )
    assert coupled_ns.converged

    # 4. 2D solve_coupled_electro_thermal parameter & NaN validation
    mask = np.ones((4, 8), dtype=bool)
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, 0] = True
    snk[:, -1] = True
    with pytest.raises(ValueError, match="max_iter"):
        solve_coupled_electro_thermal(mask, 1e-3, 1e-3, T_1OZ, src, snk, 1.0, 10.0, max_iter=0)
    with pytest.raises(ValueError, match="tol_c"):
        solve_coupled_electro_thermal(mask, 1e-3, 1e-3, T_1OZ, src, snk, 1.0, 10.0, tol_c=0.0)
    with pytest.raises(ValueError, match="device_power_w"):
        solve_coupled_electro_thermal(
            mask, 1e-3, 1e-3, T_1OZ, src, snk, 1.0, 10.0, device_power_w=-1.0
        )


# ===========================================================================
# Source: test_thermal_kernel.py
# ===========================================================================


@pytest.fixture(autouse=True)
def clear_cache():
    study.clear_thermal_study_cache()
    yield
    study.clear_thermal_study_cache()


def test_symmetric_copper_sheet_spreading_matches_discrete_cosine_mode():
    # Insulated edges and equal heating on both faces eliminate vertical flux.
    # The constant and first cosine modes have known discrete conductances.
    nx, ny = 36, 12
    dx, dy = 1.0, 0.5
    copper, spacing, h = 35e-6, 1.6e-3, 8.0
    model = CachedThermalModel.from_specs(
        [
            ThermalLayerSpec("T", copper, 1.0, z_mm=0),
            ThermalLayerSpec("B", copper, 1.0, z_mm=spacing * 1000),
        ],
        np.arange(nx) * dx,
        np.arange(ny) * dy,
        dx,
        dy,
        materials=ThermalMaterialProps(
            include_radiation=False, h_conv_top_w_per_m2k=h, h_conv_bottom_w_per_m2k=h
        ),
    )
    mode = np.cos(np.pi * (np.arange(nx) + 0.5) / nx)
    power = np.broadcast_to(1e-4 * (1 + 0.8 * mode), (2, ny, nx))
    result = model.solve_with_joule(power)
    film = h * dx * dy * 1e-6
    sheet = 385 * copper + 0.8 * (spacing - copper) / 2
    lateral = 4 * sheet * dy / dx * np.sin(np.pi / (2 * nx)) ** 2
    expected = 1e-4 / film + 8e-5 * mode / (film + lateral)
    np.testing.assert_allclose(
        result.temp_rise_c, np.broadcast_to(expected, power.shape), atol=1e-7
    )
    assert result.ambient_heat_w == pytest.approx(power.sum(), abs=1e-9)


def _model(solver="auto", clamps=()):
    axis = np.arange(16, dtype=float)
    sources = [
        HeatSourceSpec("U", "T", (5.0, 7.0, 2.0, 2.0), 0.02, theta_jb_c_per_w=5.0),
        HeatSourceSpec("R", "T", (11.0, 8.0, 3.0, 2.0), 0.01),
        HeatSourceSpec("R2", "T", (11.0, 8.0, 3.0, 2.0), 0.005),
        HeatSourceSpec("C", "T", (0.0, 5.0, 0.5, 0.5), 0.001),
    ]
    return CachedThermalModel.from_specs(
        [ThermalLayerSpec("T", 35e-6, 0.7)],
        axis,
        axis,
        1.0,
        1.0,
        heat_sources=sources,
        solver=solver,
        amg_threshold=0,
        materials=ThermalMaterialProps(edge_clamps=clamps),
    )


@pytest.mark.parametrize("solver", ["auto", "pyamg"])
@pytest.mark.parametrize("clamped", [True, False])
def test_multi_rhs_reciprocity_and_clamps(monkeypatch, solver, clamped):
    clamps = (ThermalEdgeClamp((0, 0), (0, 15), 0.2, 26.0),) if clamped else ()
    model = _model(solver, clamps)
    model.solve_with_joule(rad_max_iter=30)
    a = model._last_converged_matrix
    q = model.heat_injection[model._last_converged_free, :].toarray()
    expected = q.T @ spsolve(a, q)
    monkeypatch.setattr(model, "_solve_spd", lambda *a, **k: pytest.fail("scalar RHS"))
    self_rth = model.compute_device_self_rth_c_per_w()
    np.testing.assert_allclose(model.thermal_resistance_matrix, expected, atol=2.0e-5)
    np.testing.assert_allclose(
        list(self_rth.values()), np.maximum(expected.diagonal(), 1.0e-6), atol=2.0e-5
    )
    np.testing.assert_allclose(
        model.thermal_resistance_matrix, model.thermal_resistance_matrix.T, atol=2.0e-5
    )
    assert self_rth["R"] == pytest.approx(self_rth["R2"])
    if clamped:
        assert np.all(model.thermal_resistance_matrix[-1] == 0)
    else:
        lu = GridFactor(model, a)
        np.testing.assert_allclose(a @ lu.solve(q), q, atol=1.0e-11)


def _payload(p=0.2):
    return dict(
        dx_mm=1.0,
        devices=[dict(refdes="U1", dissipation_w=p), dict(refdes="Q1", dissipation_w=0.08)],
    )


def test_lru_byte_cap_and_exception_cleanup():
    cache = ThermalCache(capacity=1, max_bytes=16 * 1024**2)
    with cache.lease("a", _model) as a:
        a.model.solve_with_joule()
    assert cache.bytes >= a.model._lu_factor.nnz * 16
    with cache.lease("a", _model) as hit:
        assert hit is a
    with cache.lease("b", _model):
        pass
    with pytest.raises(RuntimeError), cache.lease("a", _model) as new:
        assert new is not a
        raise RuntimeError("interrupted")
    cache.clear()
    cache.max_bytes = 10
    with cache.lease("a", _model):
        pass
    assert cache.bytes == 0 and not cache._busy


def test_concurrent_same_mesh_does_not_mix_powers():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 1.0)
    powers = [0.12, 0.33, 0.17, 0.25]

    def trial(power):
        return study.thermal_trial(board, _payload(power), lambda _: grid)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(trial, powers))
    for result, power in zip(results, powers, strict=True):
        assert result["device_power_w"] == pytest.approx(0.08 + power)
        assert result["heat_balance_error_w"] < 1.0e-7
    assert np.array_equal(np.argsort(powers), np.argsort([r["peak_temp_c"] for r in results]))


def test_projection_uses_cell_centres_and_all_layers():
    model = _model()
    coarse = model.solve_with_joule()
    y, x = np.mgrid[0:16, 0:16]
    coarse = replace(coarse, temperature_c=(25.0 + x + 2 * y)[None, :, :])
    axis = np.arange(0.25, 15, 0.5)
    fine = CachedThermalModel.from_specs([ThermalLayerSpec("T", 35e-6)], axis, axis, 0.5, 0.5)
    np.testing.assert_allclose(
        prolong_temperature(coarse, fine)[0], 25.0 + axis[None, :] + 2 * axis[:, None]
    )


def test_thermal_clip_preserves_split_islands_and_face_conductance(monkeypatch):
    from eprjphys.solvers.mesh_25d import _foil_graph, _polygon_cell_areas

    axis = np.arange(64) + 0.5
    rect = shapely.box
    foil = shapely.union_all(
        [
            rect(0.25, 0.25, 49.1, 63.6).difference(rect(3.1, 4.2, 49.0, 41.7)),
            rect(9.1, 14.15, 31.8, 14.29),
            rect(10.3, 14.42, 36.2, 14.97),
            shapely.Point(30.0, 35.0)
            .buffer(4.5)
            .difference(shapely.Point(30.0, 35.0).buffer(1.25)),
        ]
    )
    area = _polygon_cell_areas(foil, axis, axis, 1.0, 1.0)
    fast = _foil_graph(foil, area, axis, axis, 1.0, 1.0)
    monkeypatch.setattr(shapely.lib, "clip_by_rect", None)
    exact = _foil_graph(foil, area, axis, axis, 1.0, 1.0)
    assert len(fast.secondary_cells) > 10
    for name in ("u", "v", "secondary_cells"):
        np.testing.assert_array_equal(getattr(exact, name), getattr(fast, name))
    for name in ("substrate_factor", "width_over_pitch"):
        np.testing.assert_allclose(getattr(exact, name), getattr(fast, name), atol=1.0e-11)


def test_operator_invalidates_on_copper_stackup_pitch_and_contact(monkeypatch):
    board = _make_board_with_ic_footprints()
    builds = []
    build = study._build_trial_model

    def record(*args):
        builds.append(build(*args))
        return builds[-1]

    def run(data):
        return study.thermal_trial(
            board, data, lambda pitch: BoardDiscretization(board, pitch), stage="temperature"
        )

    monkeypatch.setattr(study, "_build_trial_model", record)
    run(_payload())
    run(_payload(0.3))
    assert len(builds) == 1
    board.polygons.pop()
    run(_payload())
    board.stackup[1] = replace(board.stackup[1], thickness_m=0.001)
    run(_payload())
    run(_payload() | {"dx_mm": 0.75})
    other = _payload()
    other["devices"][0]["theta_jb_c_per_w"] = 13.0
    other["devices"][0]["theta_jc_c_per_w"] = 10.0
    run(other)
    assert len(builds) == 5
