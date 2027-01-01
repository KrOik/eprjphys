"""Analytical benchmarks, singularity guard, connector parity, and full-stack tests for
the unified affine boundary solver and vacuum-chassis workflow."""

from __future__ import annotations

import argparse
import math
from dataclasses import replace

import numpy as np
import pytest

from eprjphys.cli.physics import _thermal_cli_options
from eprjphys.core.intent import PowerIntent, ThermalEnvironmentIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    Pad,
    StackupLayer,
    ThermalEdgeClamp,
    TraceSegment,
)
from eprjphys.demo import demo_board_path
from eprjphys.mcp.schemas.gate_inputs import ThermalEnvironment
from eprjphys.mcp.schemas.power import PowerSolveRequest, PowerThermalSolveRequest
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions
from eprjphys.orchestration.thermal_study import _build_trial_model
from eprjphys.services.power_service import (
    run_power_thermal_catalog,
    run_power_thermal_solve,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.thermal_3d_voxel import ThermalInterfaceSpec, ThermalSolid3DSpec
from eprjphys.solvers.thermal_25d import (
    CELSIUS_TO_KELVIN,
    STEFAN_BOLTZMANN,
    BoardHeatSinkSpec,
    CachedThermalModel,
    ChassisContactSpec,
    ThermalLayerSpec,
    build_thermal_material_props,
    extract_board_end_heat_sinks,
    solve_coupled_electro_thermal_from_board,
    solve_thermal_25d,
)
from eprjphys.solvers.thermal_runtime import initial_board_rise

pytestmark = pytest.mark.analytical


# ---------------------------------------------------------------------------
# 1. Analytical vacuum radiation benchmark
# ---------------------------------------------------------------------------


def test_analytical_vacuum_radiation_plate_benchmark():
    """Uniform square plate in vacuum with T_rad = -150 C matches exact Stefan-Boltzmann."""
    l_mm = 40.0
    dx = 2.0
    nx = int(round(l_mm / dx))
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    area_m2 = (l_mm * 1e-3) ** 2

    power_w = 5.0
    eps = 0.85
    t_rad_c = -150.0
    t_amb_c = 25.0
    t_rad_k = t_rad_c + CELSIUS_TO_KELVIN
    t_exact_k = (power_w / (2.0 * eps * STEFAN_BOLTZMANN * area_m2) + t_rad_k**4) ** 0.25
    t_exact_c = t_exact_k - CELSIUS_TO_KELVIN

    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=True,
        emissivity=eps,
        radiation_sink_temp_c=t_rad_c,
    )
    joule = np.full((2, nx, nx), power_w / (2 * nx * nx), dtype=np.float64)

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats,
        rad_tol_c=1e-6,
    )
    assert res.boundary_converged
    assert abs(res.mean_temp_c - t_exact_c) < 0.1
    assert abs(res.peak_temp_c - t_exact_c) < 0.1
    assert res.face_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res.face_radiation_heat_w == pytest.approx(power_w, rel=1e-6)
    assert res.heat_balance_error_w < 1e-6 * power_w


def test_vacuum_radiation_with_coating_series_resistance_and_cold_start():
    """Verify coating series-resistance film() balance with T_rad != T_amb and initial_board_rise."""
    l_mm = 40.0
    dx = 4.0
    nx = int(round(l_mm / dx))
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    area_m2 = (l_mm * 1e-3) ** 2
    power_w = 4.0
    eps = 0.85
    t_rad_c = -150.0
    t_amb_c = 25.0
    r_coat = 0.002  # m^2*K/W

    mats = replace(
        build_thermal_material_props(
            ambient_temp_c=t_amb_c,
            convection="vacuum",
            radiation=True,
            emissivity=eps,
            radiation_sink_temp_c=t_rad_c,
        ),
        coating_top_m2k_per_w=r_coat,
        coating_bottom_m2k_per_w=r_coat,
    )
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=t_amb_c,
        materials=mats,
    )
    cold = initial_board_rise(model, power_w)
    assert cold is not None
    t_rad_k = t_rad_c + CELSIUS_TO_KELVIN
    t_amb_k = t_amb_c + CELSIUS_TO_KELVIN
    expected_rise = (power_w / (2.0 * eps * STEFAN_BOLTZMANN * area_m2) + t_rad_k**4) ** 0.25 - t_amb_k
    assert float(cold[0]) == pytest.approx(expected_rise, rel=1e-6)

    joule = np.full((2, nx, nx), power_w / (2 * nx * nx), dtype=np.float64)
    res = model.solve_with_joule(joule_power_map_w=joule, rad_tol_c=1e-6)
    t_surf_k = (power_w / (2.0 * eps * STEFAN_BOLTZMANN * area_m2) + t_rad_k**4) ** 0.25
    q_flux = power_w / (2.0 * area_m2)
    t_cu_exact_c = (t_surf_k - CELSIUS_TO_KELVIN) + r_coat * q_flux
    assert res.boundary_converged
    assert abs(res.mean_temp_c - t_cu_exact_c) < 0.05
    assert res.face_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res.heat_balance_error_w < 1e-6 * power_w


# ---------------------------------------------------------------------------
# 2. Analytical 1D fin benchmarks (Dirichlet ThermalEdgeClamp + Robin ChassisContactSpec)
# ---------------------------------------------------------------------------


def test_analytical_1d_fin_dirichlet_single_layer_edge_clamp():
    """1D copper strip with uniform heating and single-layer ThermalEdgeClamp matches theory < 0.5%."""
    dx = 0.25  # mm
    nx = 251  # cell 0 at x=0.125 mm is clamped, remaining 250 free cells (1/N = 0.4% < 0.5%)
    ny = 4
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = np.arange(ny, dtype=np.float64) * dx + 0.5 * dx
    t_cu = 70e-6
    k_cu = 385.0
    t_clamp_c = 10.0
    t_amb_c = 25.0
    width_m = ny * dx * 1e-3
    k_eff_t = k_cu * t_cu  # W/K (in-plane conductance per square on pure copper)

    # Single-layer strip in vacuum without radiation -> pure 1D conduction to clamp
    layers = [
        ThermalLayerSpec(
            name="TopLayer",
            copper_thickness_m=t_cu,
            copper_fill=1.0,
            k_cu_w_per_mk=k_cu,
            k_diel_xy_w_per_mk=1e-6,
        )
    ]
    clamp = ThermalEdgeClamp(
        start_mm=(0.5 * dx, 0.0),
        end_mm=(0.5 * dx, ny * dx),
        strip_width_mm=0.25 * dx,
        temperature_c=t_clamp_c,
        layers=("TopLayer",),
    )
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=False,
        edge_clamps=(clamp,),
    )
    # Apply uniform power on free cells (x_idx >= 1)
    p_total = 2.0
    joule = np.zeros((1, ny, nx), dtype=np.float64)
    joule[0, :, 1:] = p_total / (ny * (nx - 1))

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats,
    )
    # Exact 1D discrete/continuum profile:
    # From x_0 = 0.5 mm (clamped) to x_end = nx * dx = 51 mm (adiabatic tip), L_free = (nx - 1) * dx
    l_m = (nx - 1) * dx * 1e-3
    # Distance from clamp center x_0 = 0.5 mm to tip center x_{nx-1} = 50.5 mm is l_m.
    # For uniform generation q' = P / l_m over [0, l_m]: dT_tip = P * l_m / (2 * k_eff_t * width_m)
    dt_tip_exact = p_total * l_m / (2.0 * k_eff_t * width_m)
    t_tip_exact = t_clamp_c + dt_tip_exact
    t_profile = res.temperature_c[0, 0, :]

    assert t_profile[0] == pytest.approx(t_clamp_c, abs=1e-9)
    rel_err = abs((t_profile[-1] - t_clamp_c) - dt_tip_exact) / dt_tip_exact
    assert rel_err < 0.005, f"1D Dirichlet fin tip error {rel_err:.4%} >= 0.5%"
    assert abs(t_profile[-1] - t_tip_exact) / abs(dt_tip_exact) < 0.005
    assert len(res.clamp_heat_w) == 1
    assert res.clamp_heat_w[0] == pytest.approx(p_total, rel=1e-6)
    assert res.heat_balance_error_w < 1e-6 * p_total


def test_edge_clamp_targets_specific_layer_and_secondary_cut_cell_nodes():
    """Verify ThermalEdgeClamp.layers restricts clamping and includes secondary cut-cell foil nodes."""
    dx = 1.0
    nx, ny = 10, 6
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = np.arange(ny, dtype=np.float64) * dx + 0.5 * dx
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    clamp = ThermalEdgeClamp(
        start_mm=(0.5, 0.0),
        end_mm=(0.5, ny * dx),
        strip_width_mm=0.25,
        temperature_c=40.0,
        layers=("TopLayer",),
    )
    mats = build_thermal_material_props(
        ambient_temp_c=25.0,
        convection="vacuum",
        radiation=False,
        edge_clamps=(clamp,),
    )
    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=25.0,
        materials=mats,
    )
    # Inject a synthetic secondary cut-cell node on TopLayer cell 0 (clamped) and BottomLayer cell 0 (unclamped)
    # by testing both layer isolation on the 2-layer model directly.
    joule = np.zeros((2, ny, nx), dtype=np.float64)
    joule[1, :, -1] = 1.0 / ny  # Heat bottom layer far end
    res = model.solve_with_joule(joule_power_map_w=joule)
    # TopLayer column 0 must be clamped to 40.0 C, while BottomLayer column 0 must be hotter (unclamped)
    assert np.allclose(res.temperature_c[0, :, 0], 40.0, atol=1e-9)
    assert float(np.mean(res.temperature_c[1, :, 0])) > 40.5
    assert res.clamp_heat_w[0] == pytest.approx(1.0, rel=1e-6)
    assert res.heat_balance_error_w < 1e-6

    # Also test split cut-cell foil secondary nodes via a minimal BoardGeometry with two parallel traces in one cell
    from eprjphys.core.ir import TraceSegment

    board = BoardGeometry(
        name="split_foil_test",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (10.0, 0.0), (10.0, 6.0), (0.0, 6.0))),
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Core", index=2, kind="dielectric", thickness_m=1.5e-3),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
        ],
        traces=[
            TraceSegment(net="NET_A", layer="TopLayer", start_mm=(0.5, 2.2), end_mm=(9.5, 2.2), width_mm=0.25),
            TraceSegment(net="NET_B", layer="TopLayer", start_mm=(0.5, 2.8), end_mm=(9.5, 2.8), width_mm=0.25),
        ],
    )
    grid = BoardDiscretization(board, 1.0)
    data = {
        "convection": "vacuum",
        "radiation": False,
        "edge_cooling": False,
        "connector_cooling": False,
        "edge_clamps": [
            {
                "start_mm": [0.5, 0.0],
                "end_mm": [0.5, 6.0],
                "strip_width_mm": 0.4,
                "temperature_c": 35.0,
                "layers": ["TopLayer"],
            }
        ],
    }
    from eprjphys.orchestration.analysis import build_shared_thermal_materials

    env = ThermalEnvironmentIntent(
        convection="vacuum",
        radiation=False,
        edge_cooling=False,
        edge_clamps=data["edge_clamps"],
    )
    m_board = build_shared_thermal_materials(board, env, ambient_temp_c=25.0)
    model_split = _build_trial_model(board, data, grid, m_board, [], 25.0)
    j_split = np.zeros((model_split.n_layers, model_split.ny, model_split.nx), dtype=np.float64)
    # BoardDiscretization adds a 1-cell padding ring; heat interior column x=-2, rows 1:-1
    j_split[0, 1:-1, -2] = 0.5 / (model_split.ny - 2)
    res_split = model_split.solve_with_joule(joule_power_map_w=j_split)
    assert res_split.clamp_heat_w[0] == pytest.approx(0.5, rel=1e-5)
    assert res_split.heat_balance_error_w < 1e-6
    assert res_split.clamp_heat_w[0] == pytest.approx(0.5, rel=1e-5)
    # If secondary nodes exist on clamped cells of TopLayer, verify they are clamped to 35.0 C
    if len(model_split.sec_all_nodes):
        top_sec = (model_split.sec_all_layers == 0) & (
            model_split.x_coords_mm[model_split.sec_all_cells % model_split.nx] <= 0.9
        )
        if np.any(top_sec):
            sec_temps = model_split.ambient_temp_c + model_split._last_delta_t_flat[
                model_split.sec_all_nodes[top_sec]
            ]
            assert np.allclose(sec_temps, 35.0, atol=1e-9)


def test_analytical_1d_fin_robin_chassis_contact_benchmark():
    """1D copper strip with finite-resistance Robin ChassisContactSpec (R_tim > 0, T_chassis != T_amb)."""
    dx = 1.0  # mm
    nx = 40  # 40 mm strip
    ny = 4   # 4 mm wide
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = np.arange(ny, dtype=np.float64) * dx + 0.5 * dx
    t_cu = 70e-6
    k_cu = 385.0
    width_m = ny * dx * 1e-3
    k_eff_t = k_cu * t_cu

    t_amb_c = 25.0
    t_chassis_c = -10.0  # T_chassis != T_amb
    r_tim = 1.0e-3  # m^2*K/W -> h_contact = 1000 W/(m^2*K)
    p_total = 1.5

    # Robin contact on the first 4 mm (x in [0, 4]), uniform heating on the remaining 36 mm
    w_contact_mm = 4.0
    contact = ChassisContactSpec(
        name="cold_plate",
        region=(0.5 * w_contact_mm, 0.5 * ny * dx, w_contact_mm, ny * dx),
        sink_temp_c=t_chassis_c,
        layer="TopLayer",
        r_tim_m2k_per_w=r_tim,
    )
    layers = [
        ThermalLayerSpec(
            name="TopLayer",
            copper_thickness_m=t_cu,
            copper_fill=1.0,
            k_cu_w_per_mk=k_cu,
            k_diel_xy_w_per_mk=1e-6,
        )
    ]
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=False,
    )

    # First check uniform full-strip Robin contact: T = T_chassis + P * R_tim / A_total
    full_contact = ChassisContactSpec(
        name="full_pad",
        region=(0.5 * nx * dx, 0.5 * ny * dx, nx * dx, ny * dx),
        sink_temp_c=t_chassis_c,
        layer="TopLayer",
        r_tim_m2k_per_w=r_tim,
    )
    full_area_m2 = (nx * dx * 1e-3) * width_m
    joule_full = np.full((1, ny, nx), p_total / (ny * nx), dtype=np.float64)
    res_full = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule_full,
        ambient_temp_c=t_amb_c,
        materials=mats,
        chassis_contacts=(full_contact,),
    )
    t_exact_full = t_chassis_c + p_total * r_tim / full_area_m2
    assert res_full.mean_temp_c == pytest.approx(t_exact_full, rel=1e-5)
    assert res_full.chassis_heat_w == pytest.approx(p_total, rel=1e-6)
    assert res_full.heat_balance_error_w < 1e-6 * p_total

    # Second check 1D fin with heat injected at tip x = L and Robin contact on x in [0, w_contact]
    # Exact 1D fin with Robin base:
    # Over contact zone [0, w_c]: d^2T/dx^2 - m^2 (T - T_chassis) = 0, m = sqrt(1 / (R_tim * k_cu * t_cu))
    # Thermal resistance of contact zone at x = w_c is R_base = 1 / (k_eff_t * width_m * m * tanh(m * w_c))
    # Over adiabatic heated/conducting zone [w_c, L]: heat P flows across L_cond = L - w_c - 0.5*dx
    joule_tip = np.zeros((1, ny, nx), dtype=np.float64)
    joule_tip[0, :, -1] = p_total / ny
    res_fin = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule_tip,
        ambient_temp_c=t_amb_c,
        materials=mats,
        chassis_contacts=(contact,),
    )
    m_fin = math.sqrt(1.0 / (r_tim * k_eff_t))
    w_c_m = w_contact_mm * 1e-3
    r_base = 1.0 / (k_eff_t * width_m * m_fin * math.tanh(m_fin * w_c_m))
    l_cond_m = (x[-1] - w_contact_mm) * 1e-3
    r_cond = l_cond_m / (k_eff_t * width_m)
    dt_tip_theory = p_total * (r_base + r_cond)
    dt_tip_sim = float(res_fin.temperature_c[0, 0, -1]) - t_chassis_c
    rel_err = abs(dt_tip_sim - dt_tip_theory) / dt_tip_theory
    assert rel_err < 0.005, f"1D Robin fin error {rel_err:.4%} >= 0.5%"
    assert res_fin.chassis_heat_w == pytest.approx(p_total, rel=1e-6)
    assert res_fin.heat_balance_error_w < 1e-6 * p_total


def test_chassis_contact_circle_polygon_lumped_and_board_sink_temp():
    """Verify circular, polygonal, lumped ChassisContactSpec and BoardHeatSinkSpec.sink_temp_c."""
    dx = 2.0
    nx = 15
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    mats = build_thermal_material_props(
        ambient_temp_c=25.0,
        convection="vacuum",
        radiation=False,
    )
    contacts = (
        ChassisContactSpec(
            name="circle_boss",
            region=(8.0, 8.0, 3.0),
            sink_temp_c=15.0,
            layer="BottomLayer",
            r_tim_m2k_per_w=5e-4,
        ),
        ChassisContactSpec(
            name="poly_pad",
            region=((18.0, 18.0), (26.0, 18.0), (26.0, 26.0), (18.0, 26.0)),
            sink_temp_c=10.0,
            layers=("TopLayer", "BottomLayer"),
            conductance_w_per_k=0.5,
        ),
    )
    board_sinks = (
        BoardHeatSinkSpec(
            name="J1",
            region=(15.0, 5.0, 4.0, 4.0),
            conductance_w_per_k=0.2,
            layer="TopLayer",
            sink_temp_c=20.0,
        ),
    )
    joule = np.full((2, nx, nx), 3.0 / (2 * nx * nx), dtype=np.float64)
    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=25.0,
        materials=mats,
        board_sinks=board_sinks,
        chassis_contacts=contacts,
    )
    assert res.chassis_heat_w > 0.0
    assert res.board_sink_heat_w > 0.0
    assert res.chassis_heat_w + res.board_sink_heat_w == pytest.approx(3.0, rel=1e-6)
    assert res.heat_balance_error_w < 1e-6 * 3.0


# ---------------------------------------------------------------------------
# 3. Pre-solve singularity guard tests
# ---------------------------------------------------------------------------


def test_singularity_guard_rejects_pure_neumann_vacuum():
    """Vacuum + radiation=False + no clamps/sinks raises deterministic ValueError before solve."""
    x = np.arange(5, dtype=np.float64) * 2.0 + 1.0
    y = x.copy()
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0)]
    mats = build_thermal_material_props(
        ambient_temp_c=25.0,
        convection="vacuum",
        radiation=False,
    )
    joule = np.full((1, 5, 5), 0.04, dtype=np.float64)
    with pytest.raises(ValueError, match="Singular thermal problem"):
        solve_thermal_25d(
            layers=layers,
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
            joule_power_map_w=joule,
            materials=mats,
        )


def test_singularity_guard_detects_isolated_ungrounded_board_island():
    """Two disconnected islands where only one has a chassis contact raises ValueError."""
    x = np.arange(9, dtype=np.float64) * 2.0 + 1.0
    y = np.arange(4, dtype=np.float64) * 2.0 + 1.0
    a_board = np.ones((4, 9), dtype=np.float64)
    a_board[:, 4] = 0.0  # Split into left island (cols 0..3) and right island (cols 5..8)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0)]
    mats = build_thermal_material_props(
        ambient_temp_c=25.0,
        convection="vacuum",
        radiation=False,
    )
    contact_left_only = ChassisContactSpec(
        name="left_only",
        region=(3.0, 4.0, 4.0, 4.0),
        sink_temp_c=25.0,
        layer="TopLayer",
        conductance_w_per_k=1.0,
    )
    joule = np.full((1, 4, 9), 0.01, dtype=np.float64)
    with pytest.raises(ValueError, match="isolated board island"):
        solve_thermal_25d(
            layers=layers,
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
            joule_power_map_w=joule,
            materials=mats,
            board_area_fraction=a_board,
            chassis_contacts=(contact_left_only,),
        )


# ---------------------------------------------------------------------------
# 4. Connector override parity test (thermal_study.py vs thermal_25d.py)
# ---------------------------------------------------------------------------


def test_connector_conductance_override_preserves_unmentioned_sinks():
    """Overriding one connector in thermal_study.py retains unmentioned connectors & mounting holes."""
    board = BoardGeometry(
        name="connector_parity_test",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0))),
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Core", index=2, kind="dielectric", thickness_m=1.5e-3),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
        ],
        components=[
            Component(
                refdes="J1", component_id="c1", value="Header", footprint="HDR_2X2",
                layer="TopLayer", x_mm=5.0, y_mm=15.0,
            ),
            Component(
                refdes="J2", component_id="c2", value="Header", footprint="HDR_2X2",
                layer="TopLayer", x_mm=35.0, y_mm=15.0,
            ),
            Component(
                refdes="H1", component_id="c3", value="Mount", footprint="M3",
                layer="TopLayer", x_mm=5.0, y_mm=5.0,
            ),
        ],
        pads=[
            Pad(
                refdes="J1", pin="1", net="VCC", layer="TopLayer",
                x_mm=4.5, y_mm=14.0, width_mm=1.6, height_mm=1.6, drill_mm=0.9,
            ),
            Pad(
                refdes="J1", pin="2", net="GND", layer="TopLayer",
                x_mm=4.5, y_mm=16.5, width_mm=1.6, height_mm=1.6, drill_mm=0.9,
            ),
            Pad(
                refdes="J2", pin="1", net="VCC", layer="TopLayer",
                x_mm=35.5, y_mm=14.0, width_mm=1.6, height_mm=1.6, drill_mm=0.9,
            ),
            Pad(
                refdes="J2", pin="2", net="GND", layer="TopLayer",
                x_mm=35.5, y_mm=16.5, width_mm=1.6, height_mm=1.6, drill_mm=0.9,
            ),
            Pad(
                refdes="H1", pin="1", net="GND", layer="TopLayer",
                x_mm=5.0, y_mm=5.0, width_mm=5.5, height_mm=5.5, drill_mm=3.2,
            ),
        ],
    )
    all_sinks = extract_board_end_heat_sinks(board)
    refs = {sk.name.split(".", 1)[0] for sk in all_sinks}
    assert {"J1", "J2"}.issubset(refs), f"Expected J1 and J2 in auto-detected sinks, got {refs}"

    # Reference scaling from thermal_25d.py logic
    override = {"J1": 0.25}
    totals: dict[str, float] = {}
    for sk in all_sinks:
        rk = sk.name.split(".", 1)[0]
        totals[rk] = totals.get(rk, 0.0) + sk.conductance_w_per_k
    expected_sinks = [
        replace(sk, conductance_w_per_k=sk.conductance_w_per_k * override["J1"] / totals["J1"])
        if sk.name.split(".", 1)[0] == "J1"
        else sk
        for sk in all_sinks
    ]
    expected_total_g = sum(sk.conductance_w_per_k for sk in expected_sinks)

    grid = BoardDiscretization(board, 2.0)
    mats = build_thermal_material_props(ambient_temp_c=25.0, convection="horizontal")
    model = _build_trial_model(
        board,
        {
            "connector_cooling": True,
            "connector_conductance_w_per_k": override,
            "edge_cooling": True,
        },
        grid,
        mats,
        [],
        25.0,
    )
    assert model.board_sink_diag is not None
    # Total diagonal conductance must equal sum of J1 (overridden) + J2 + H1 (preserved)
    assert float(model.board_sink_diag.sum()) == pytest.approx(expected_total_g, rel=1e-6)
    # Specifically verify it is strictly greater than J1 alone (0.25)
    assert float(model.board_sink_diag.sum()) > 0.25 + 1e-4


# ---------------------------------------------------------------------------
# 5. End-to-end surface tests (Intent, Schemas, MCP, CLI, PowerService)
# ---------------------------------------------------------------------------


def test_intent_schemas_mcp_and_cli_vacuum_chassis_contracts():
    """Verify Intent YAML, ThermalSolveOptions, MCP schemas, and CLI options accept vacuum + chassis."""
    raw_env = {
        "convection": "vacuum",
        "h_conv_top_w_per_m2k": 0.0,
        "h_conv_bottom_w_per_m2k": 0.0,
        "radiation": True,
        "emissivity": 0.9,
        "radiation_sink_temp_c": -150.0,
        "edge_clamps": [
            {
                "start_mm": [0.0, 0.0],
                "end_mm": [0.0, 20.0],
                "strip_width_mm": 2.0,
                "temperature_c": 15.0,
                "layers": ["TopLayer"],
            }
        ],
        "chassis_contacts": [
            {
                "name": "coldplate",
                "layer": "BottomLayer",
                "rect_mm": [10.0, 10.0, 12.0, 12.0],
                "r_tim_m2k_per_w": 0.001,
                "sink_temp_c": 5.0,
            }
        ],
    }
    intent_env = ThermalEnvironmentIntent.from_dict(raw_env)
    assert intent_env is not None
    assert intent_env.convection == "vacuum"
    assert intent_env.radiation_sink_temp_c == -150.0
    compact = intent_env.to_compact_dict()
    assert compact["convection"] == "vacuum"
    assert compact["radiation_sink_temp_c"] == -150.0
    assert len(compact["edge_clamps"]) == 1
    assert len(compact["chassis_contacts"]) == 1

    # Pydantic ThermalSolveOptions & MCP schemas
    opts = ThermalSolveOptions.model_validate(raw_env)
    assert opts.convection == "vacuum"
    assert opts.h_conv_top_w_per_m2k == 0.0
    assert opts.radiation_sink_temp_c == -150.0
    assert opts.edge_clamps is not None and len(opts.edge_clamps) == 1
    assert opts.chassis_contacts is not None and len(opts.chassis_contacts) == 1

    mcp_env = ThermalEnvironment.model_validate(raw_env)
    assert mcp_env.convection == "vacuum"
    assert mcp_env.h_conv_bottom_w_per_m2k == 0.0

    mcp_req = PowerThermalSolveRequest.model_validate({**raw_env, "board_path": "demo.eprj3"})
    assert mcp_req.convection == "vacuum"
    assert mcp_req.radiation_sink_temp_c == -150.0

    power_req = PowerSolveRequest.model_validate({"board_path": "demo.eprj3", "convection": "vacuum"})
    assert power_req.convection == "vacuum"

    # CLI _thermal_cli_options
    ns = argparse.Namespace(
        config=None,
        ambient_c=25.0,
        dx_mm=1.0,
        convection="vacuum",
        radiation_sink_c=-150.0,
        airflow=None,
        mesh_check=False,
        include_fields=False,
        device_current=None,
        device_powers=["U1=1.0"],
    )
    cli_opts = _thermal_cli_options(ns)
    assert cli_opts["convection"] == "vacuum"
    assert cli_opts["radiation_sink_temp_c"] == -150.0


@pytest.fixture(scope="module")
def demo_board():
    from eprjphys.adapters import load_board

    return load_board(demo_board_path())


@pytest.mark.integration
def test_end_to_end_demo_board_vacuum_and_chassis_solve(demo_board):
    """Run run_power_thermal_solve on the demo board in vacuum + chassis contact + clamp."""
    board_path = demo_board_path()
    cat = run_power_thermal_catalog(board_path, surface="mcp")
    comps = cat.get("components") or []
    assert comps
    first_ref = comps[0]["ref"]

    # Pick coordinates inside the board outline
    board = demo_board
    assert board.outline is not None
    copper_layers = [lay.name for lay in board.stackup if lay.kind == "copper"]
    top_layer_name = copper_layers[0]
    bot_layer_name = copper_layers[-1]
    xs = [pt[0] for pt in board.outline.exterior_mm]
    ys = [pt[1] for pt in board.outline.exterior_mm]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    cx, cy = 0.5 * (x_min + x_max), 0.5 * (y_min + y_max)

    options = {
        "dx_mm": 1.0,
        "ambient_temp_c": 25.0,
        "convection": "vacuum",
        "radiation": True,
        "emissivity": 0.85,
        "radiation_sink_temp_c": -100.0,
        "edge_cooling": False,
        "devices": [{"refdes": first_ref, "dissipation_w": 1.0}],
        "chassis_contacts": [
            {
                "name": "bottom_pad",
                "layer": bot_layer_name,
                "rect_mm": [cx, cy, 8.0, 8.0],
                "r_tim_m2k_per_w": 0.002,
                "sink_temp_c": 10.0,
            }
        ],
        "edge_clamps": [
            {
                "start_mm": [x_min + 0.5, y_min + 2.0],
                "end_mm": [x_min + 0.5, y_max - 2.0],
                "strip_width_mm": 1.0,
                "temperature_c": 15.0,
                "layers": [top_layer_name],
            }
        ],
    }
    res = run_power_thermal_solve(board_path, options, surface="mcp")
    assert res["boundary_converged"] is True
    assert res["radiation_sink_temp_c"] == pytest.approx(-100.0)
    assert res["face_convection_heat_w"] == pytest.approx(0.0, abs=1e-9)
    assert res["face_radiation_heat_w"] > 0.0
    assert res["chassis_heat_w"] != 0.0
    assert len(res["clamp_heat_w"]) == 1
    assert (
        res["face_radiation_heat_w"] + res["chassis_heat_w"] + res["clamp_total_heat_w"]
    ) == pytest.approx(res["total_thermal_power_w"], rel=1e-6)
    assert res["heat_balance_ok"] is True
    assert res["heat_balance_error_w"] < 1e-6


# ---------------------------------------------------------------------------
# 6. Chassis occlusion, thermal cache keys, and M-matrix skip guard regressions
# ---------------------------------------------------------------------------


def test_chassis_contact_occludes_convection_radiation_and_respects_layers():
    """Full-bottom cold plate eliminates phantom bottom convection/radiation without negative areas."""
    l_mm = 40.0
    dx = 4.0
    nx = int(round(l_mm / dx))
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    area_m2 = (l_mm * 1e-3) ** 2
    power_w = 2.0
    t_amb_c = 25.0
    # h_contact = 25 W/(m^2*K) -> R_tim = 0.04 m^2*K/W -> dT = 2.0 / (25 * 0.0016) = 50.0 K -> T_bot = 75.00 C
    r_tim = 0.04

    layers_2 = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    mats_conv = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="constant",
        h_conv_top_w_per_m2k=0.0,
        h_conv_bottom_w_per_m2k=5.0,
        radiation=False,
    )
    full_bottom_tim = ChassisContactSpec(
        name="cold_plate_bottom",
        region=(0.5 * l_mm, 0.5 * l_mm, l_mm, l_mm),
        sink_temp_c=t_amb_c,
        layer="BottomLayer",
        r_tim_m2k_per_w=r_tim,
    )
    joule = np.zeros((2, nx, nx), dtype=np.float64)
    joule[1, :, :] = power_w / (nx * nx)

    res = solve_thermal_25d(
        layers=layers_2,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats_conv,
        chassis_contacts=(full_bottom_tim,),
    )
    assert res.face_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res.chassis_heat_w == pytest.approx(power_w, rel=1e-6)
    assert float(np.mean(res.temperature_c[1])) == pytest.approx(75.0, abs=1e-6)
    assert res.heat_balance_error_w < 1e-9

    # Lumped conductance_w_per_k contact must also occlude its footprint area
    full_bottom_lumped = ChassisContactSpec(
        name="cold_plate_lumped",
        region=(0.5 * l_mm, 0.5 * l_mm, l_mm, l_mm),
        sink_temp_c=t_amb_c,
        layer="BottomLayer",
        conductance_w_per_k=power_w / 50.0,
    )
    res_lumped = solve_thermal_25d(
        layers=layers_2,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats_conv,
        chassis_contacts=(full_bottom_lumped,),
    )
    assert res_lumped.face_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert float(np.mean(res_lumped.temperature_c[1])) == pytest.approx(75.0, abs=1e-6)

    # Overlapping contacts on both faces with convection + radiation must clamp exposed area at 0.0
    mats_rad = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="constant",
        h_conv_top_w_per_m2k=5.0,
        h_conv_bottom_w_per_m2k=5.0,
        radiation=True,
        emissivity=0.9,
    )
    overlap_contacts = (
        full_bottom_tim,
        ChassisContactSpec(
            name="cold_plate_bottom_overlap",
            region=(0.5 * l_mm, 0.5 * l_mm, l_mm, l_mm),
            sink_temp_c=t_amb_c,
            layer="BottomLayer",
            r_tim_m2k_per_w=r_tim,
        ),
        ChassisContactSpec(
            name="cold_plate_top",
            region=(0.5 * l_mm, 0.5 * l_mm, l_mm, l_mm),
            sink_temp_c=t_amb_c,
            layer="TopLayer",
            r_tim_m2k_per_w=r_tim,
        ),
    )
    model_overlap = CachedThermalModel.from_specs(
        layers=layers_2,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=t_amb_c,
        materials=mats_rad,
        chassis_contacts=overlap_contacts,
    )
    assert model_overlap.top_prim_area_m2 is not None
    assert model_overlap.bot_prim_area_m2 is not None
    assert float(np.min(model_overlap.top_prim_area_m2)) == 0.0
    assert float(np.max(model_overlap.top_prim_area_m2)) == 0.0
    assert float(np.min(model_overlap.bot_prim_area_m2)) == 0.0
    assert float(np.max(model_overlap.bot_prim_area_m2)) == 0.0
    res_overlap = model_overlap.solve_with_joule(joule_power_map_w=joule)
    assert res_overlap.face_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res_overlap.face_radiation_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res_overlap.chassis_heat_w == pytest.approx(power_w, rel=1e-6)

    # Inner-layer-only contact must NOT occlude top or bottom exposed face areas
    layers_3 = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="Inner1", copper_thickness_m=35e-6, copper_fill=1.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0),
    ]
    inner_contact = ChassisContactSpec(
        name="inner_thermal_plane",
        region=(0.5 * l_mm, 0.5 * l_mm, l_mm, l_mm),
        sink_temp_c=t_amb_c,
        layer="Inner1",
        r_tim_m2k_per_w=r_tim,
    )
    model_inner = CachedThermalModel.from_specs(
        layers=layers_3,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=t_amb_c,
        materials=mats_rad,
        chassis_contacts=(inner_contact,),
    )
    assert model_inner.top_prim_area_m2 is not None
    assert model_inner.bot_prim_area_m2 is not None
    assert float(model_inner.top_prim_area_m2.sum()) == pytest.approx(area_m2, rel=1e-12)
    assert float(model_inner.bot_prim_area_m2.sum()) == pytest.approx(area_m2, rel=1e-12)


def _make_coupled_regression_board() -> BoardGeometry:
    """Minimal 2-layer board with a clean power rail for coupled thermal cache & guard tests."""
    return BoardGeometry(
        name="coupled_cache_guard_board",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0))),
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Core", index=2, kind="dielectric", thickness_m=1.5e-3),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
        ],
        components=[
            Component(
                refdes="U1", component_id="c1", value="SRC", footprint="PAD",
                layer="TopLayer", x_mm=2.0, y_mm=5.0,
            ),
            Component(
                refdes="U2", component_id="c2", value="SNK", footprint="PAD",
                layer="TopLayer", x_mm=18.0, y_mm=5.0,
            ),
        ],
        pads=[
            Pad(
                refdes="U1", pin="1", net="VCC", layer="TopLayer",
                x_mm=2.0, y_mm=5.0, width_mm=2.0, height_mm=2.0,
            ),
            Pad(
                refdes="U2", pin="1", net="VCC", layer="TopLayer",
                x_mm=18.0, y_mm=5.0, width_mm=2.0, height_mm=2.0,
            ),
        ],
        traces=[
            TraceSegment(
                net="VCC", layer="TopLayer", start_mm=(2.0, 5.0), end_mm=(18.0, 5.0), width_mm=2.0,
            ),
        ],
    )


def test_coupled_thermal_cache_keys_chassis_contacts_and_edge_clamp_layers():
    """Shared CachedDiscretization cache distinguishes chassis_contacts and edge_clamps[].layers."""
    board = _make_coupled_regression_board()
    grid = CachedDiscretization(board, 2.0, 50_000)

    def _run_coupled(env: ThermalEnvironmentIntent):
        intent = PowerIntent(thermal_env=env)
        return solve_coupled_electro_thermal_from_board(
            board=board,
            net="VCC",
            source_refs=("U1",),
            sink_refs=("U2",),
            v_source=5.0,
            total_current_a=3.0,
            intent=intent,
            ambient_temp_c=25.0,
            dx_mm=2.0,
            dy_mm=2.0,
            discretization=grid,
            use_cache=True,
            include_connector_sinks=False,
            edge_cooling=False,
        )

    # 1. Sweep chassis_contacts on the same cached BoardDiscretization
    res_none = _run_coupled(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=10.0,
            h_conv_bottom_w_per_m2k=10.0,
            radiation=False,
            edge_cooling=False,
        )
    )
    poly_list = [[2.0, 2.0], [18.0, 2.0], [18.0, 8.0], [2.0, 8.0]]
    res_cold = _run_coupled(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=10.0,
            h_conv_bottom_w_per_m2k=10.0,
            radiation=False,
            edge_cooling=False,
            chassis_contacts=[
                {
                    "name": "cold_plate",
                    "layer": "BottomLayer",
                    "polygon_mm": poly_list,
                    "r_tim_m2k_per_w": 1.0e-3,
                    "sink_temp_c": 10.0,
                }
            ],
        )
    )
    res_hot = _run_coupled(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=10.0,
            h_conv_bottom_w_per_m2k=10.0,
            radiation=False,
            edge_cooling=False,
            chassis_contacts=[
                {
                    "name": "cold_plate",
                    "layer": "BottomLayer",
                    "polygon_mm": poly_list,
                    "r_tim_m2k_per_w": 1.0e-3,
                    "sink_temp_c": 50.0,
                }
            ],
        )
    )
    assert res_cold.thermal_result.mean_temp_c < res_none.thermal_result.mean_temp_c - 5.0
    assert res_hot.thermal_result.mean_temp_c > res_none.thermal_result.mean_temp_c + 10.0
    assert res_cold.thermal_result.chassis_heat_w > 0.0

    # Equivalent tuple polygon region should reuse the cached thermal model (LRU hit, no rebuild)
    cached_model_ids_before = {id(entry[0]) for entry in grid._thermal_models.values()}
    assert len(cached_model_ids_before) == 2
    res_cold_repeat = _run_coupled(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=10.0,
            h_conv_bottom_w_per_m2k=10.0,
            radiation=False,
            edge_cooling=False,
            chassis_contacts=[
                {
                    "name": "cold_plate",
                    "layer": "BottomLayer",
                    "polygon_mm": tuple(tuple(pt) for pt in poly_list),
                    "r_tim_m2k_per_w": 1.0e-3,
                    "sink_temp_c": 10.0,
                }
            ],
        )
    )
    cached_model_ids_after = {id(entry[0]) for entry in grid._thermal_models.values()}
    assert cached_model_ids_after == cached_model_ids_before
    assert res_cold_repeat.thermal_result.mean_temp_c == pytest.approx(
        res_cold.thermal_result.mean_temp_c, abs=1e-9
    )

    # 2. Sweep edge_clamps[].layers on the same cached BoardDiscretization
    res_clamp_top = _run_coupled(
        ThermalEnvironmentIntent(
            convection="vacuum",
            radiation=False,
            edge_cooling=False,
            edge_clamps=[
                {
                    "start_mm": [0.5, 0.0],
                    "end_mm": [0.5, 10.0],
                    "strip_width_mm": 1.5,
                    "temperature_c": 15.0,
                    "layers": ["TopLayer"],
                }
            ],
        )
    )
    res_clamp_bot = _run_coupled(
        ThermalEnvironmentIntent(
            convection="vacuum",
            radiation=False,
            edge_cooling=False,
            edge_clamps=[
                {
                    "start_mm": [0.5, 0.0],
                    "end_mm": [0.5, 10.0],
                    "strip_width_mm": 1.5,
                    "temperature_c": 15.0,
                    "layers": ["BottomLayer"],
                }
            ],
        )
    )
    # Clamping only TopLayer vs only BottomLayer must produce distinct layer temperatures
    top_diff = float(
        np.max(
            np.abs(
                res_clamp_top.thermal_result.temperature_c[0]
                - res_clamp_bot.thermal_result.temperature_c[0]
            )
        )
    )
    bot_diff = float(
        np.max(
            np.abs(
                res_clamp_top.thermal_result.temperature_c[1]
                - res_clamp_bot.thermal_result.temperature_c[1]
            )
        )
    )
    assert top_diff > 0.1
    assert bot_diff > 0.1


def test_large_grid_m_matrix_skip_guard_blocks_non_ambient_chassis_and_radiation_sinks(monkeypatch):
    """M-matrix skip guard must not skip thermal re-solves with non-ambient chassis or radiation sinks."""
    board = _make_coupled_regression_board()
    orig_from_specs = CachedThermalModel.from_specs
    orig_solve_with_joule = CachedThermalModel.solve_with_joule
    solve_calls = 0

    def _patched_from_specs(*args, **kwargs):
        model = orig_from_specs(*args, **kwargs)
        # Force the large-grid skip guard threshold (n_grid >= 50_000) without a slow mesh
        model.n_grid = 50_000
        return model

    def _counting_solve_with_joule(self, *args, **kwargs):
        nonlocal solve_calls
        solve_calls += 1
        return orig_solve_with_joule(self, *args, **kwargs)

    monkeypatch.setattr(CachedThermalModel, "from_specs", _patched_from_specs)
    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", _counting_solve_with_joule)

    def _run(env: ThermalEnvironmentIntent):
        nonlocal solve_calls
        solve_calls = 0
        res = solve_coupled_electro_thermal_from_board(
            board=board,
            net="VCC",
            source_refs=("U1",),
            sink_refs=("U2",),
            v_source=5.0,
            total_current_a=1.0,
            intent=PowerIntent(thermal_env=env),
            ambient_temp_c=25.0,
            dx_mm=2.0,
            dy_mm=2.0,
            tol_c=5.0e-2,
            use_cache=True,
            include_connector_sinks=False,
            edge_cooling=False,
        )
        return res, solve_calls

    # Control: ambient sinks allow the large-grid skip guard to skip step >= 2
    res_ambient, calls_ambient = _run(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=15.0,
            h_conv_bottom_w_per_m2k=15.0,
            radiation=False,
            edge_cooling=False,
        )
    )
    assert res_ambient.iterations >= 2
    assert calls_ambient < res_ambient.iterations

    # Non-ambient chassis contact must block the skip guard
    res_chassis, calls_chassis = _run(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=15.0,
            h_conv_bottom_w_per_m2k=15.0,
            radiation=False,
            edge_cooling=False,
            chassis_contacts=[
                {
                    "name": "cold_plate",
                    "layer": "BottomLayer",
                    "rect_mm": [10.0, 5.0, 16.0, 8.0],
                    "r_tim_m2k_per_w": 5.0e-3,
                    "sink_temp_c": 10.0,
                }
            ],
        )
    )
    assert res_chassis.iterations >= 2
    assert calls_chassis == res_chassis.iterations

    # Non-ambient radiation_sink_temp_c must block the skip guard
    res_rad, calls_rad = _run(
        ThermalEnvironmentIntent(
            convection="constant",
            h_conv_top_w_per_m2k=15.0,
            h_conv_bottom_w_per_m2k=15.0,
            radiation=True,
            emissivity=0.85,
            radiation_sink_temp_c=-100.0,
            edge_cooling=False,
        )
    )
    assert res_rad.iterations >= 2
    assert calls_rad == res_rad.iterations


@pytest.mark.parametrize("t_rad_c", [80.0, -40.0, 25.0])
def test_vacuum_zero_power_solids_3d_radiation_equilibrium(t_rad_c: float):
    """Zero-power coupled 3D solid + PCB in vacuum must equilibrate to T_rad (zeroth law)."""
    dx = 4.0
    nx = 5
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    t_amb_c = 25.0

    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=-1.6),
    ]
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=t_rad_c,
    )
    solid = ThermalSolid3DSpec(
        name="plastic_housing",
        box_mm=(4.0, 4.0, 0.0, 16.0, 16.0, 4.0),
        k_w_per_mk=0.25,
        rho_cp_j_per_m3k=1.5e6,
        emissivity=0.85,
        attach_layer="TopLayer",
        interface=ThermalInterfaceSpec(t_tim_m=0.2e-3, k_tim_w_per_mk=1.5, r_c1_m2k_per_w=1.0e-5),
        voxel_size_mm=(4.0, 4.0, 2.0),
    )

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=t_amb_c,
        materials=mats,
        solids_3d=(solid,),
        rad_tol_c=1e-6,
    )

    assert res.boundary_converged
    assert abs(res.peak_temp_c - t_rad_c) < 1e-3
    assert abs(res.mean_temp_c - t_rad_c) < 1e-3
    s_res = res.solid_results["plastic_housing"]
    assert abs(s_res.peak_temp_c - t_rad_c) < 1e-3
    assert abs(s_res.mean_temp_c - t_rad_c) < 1e-3
    assert abs(s_res.min_temp_c - t_rad_c) < 1e-3
    assert res.solid_convection_heat_w == pytest.approx(0.0, abs=1e-12)
    assert res.heat_balance_error_w < 1e-9


def test_solids_3d_ambient_radiation_sink_parity():
    """Explicit T_rad == T_amb (d_rad == 0) matches default radiation_sink_temp_c=None."""
    dx = 4.0
    nx = 5
    x = np.arange(nx, dtype=np.float64) * dx + 0.5 * dx
    y = x.copy()
    t_amb_c = 25.0

    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=-1.6),
    ]
    solid = ThermalSolid3DSpec(
        name="al_block",
        box_mm=(4.0, 4.0, 0.0, 16.0, 16.0, 4.0),
        k_w_per_mk=120.0,
        rho_cp_j_per_m3k=2.4e6,
        emissivity=0.85,
        attach_layer="TopLayer",
        interface=ThermalInterfaceSpec(t_tim_m=0.2e-3, k_tim_w_per_mk=3.0, r_c1_m2k_per_w=1.0e-5),
        voxel_size_mm=(4.0, 4.0, 2.0),
    )
    joule = np.full((2, nx, nx), 1.0 / (2 * nx * nx), dtype=np.float64)

    mats_default = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="horizontal",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=None,
    )
    mats_explicit = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="horizontal",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=t_amb_c,
    )
    res_default = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats_default,
        solids_3d=(solid,),
        rad_tol_c=1e-6,
    )
    res_explicit = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx,
        dy_mm=dx,
        joule_power_map_w=joule,
        ambient_temp_c=t_amb_c,
        materials=mats_explicit,
        solids_3d=(solid,),
        rad_tol_c=1e-6,
    )

    assert res_default.boundary_converged and res_explicit.boundary_converged
    assert res_explicit.peak_temp_c == pytest.approx(res_default.peak_temp_c, abs=1e-9)
    assert res_explicit.solid_results["al_block"].mean_temp_c == pytest.approx(
        res_default.solid_results["al_block"].mean_temp_c, abs=1e-9
    )
    assert res_explicit.solid_radiation_heat_w == pytest.approx(
        res_default.solid_radiation_heat_w, abs=1e-9
    )
    assert res_explicit.heat_balance_error_w < 1e-6
