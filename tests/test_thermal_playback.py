"""Transient time-grid contracts, 2nd-order CN+Rannacher, Joule coupling, PWM, and package Cj."""

import math
import time

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
)
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.demo import demo_board_path
from eprjphys.server.thermal_playback import playback, time_grid
from eprjphys.solvers.dc_ir_25d import CachedDCIRModel
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.multiphysics_core.convergence import evaluate_refinement_series
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    solve_transient_thermal_25d,
)


def test_event_alignment():
    assert time_grid(dict(heat_s=5, cool_s=3, dt_s=2)) == [0, 2, 4, 5, 7, 8]


@pytest.mark.parametrize("bad", [0, -1, True, math.inf, math.nan, "1", 0.001])
def test_invalid_or_over_budget(bad):
    with pytest.raises(ValueError):
        time_grid(dict(heat_s=10, cool_s=0, dt_s=bad))


def test_uniform_plate_rc_convergence():
    # Uniform initial state, insulated sides, two constant films. No lateral heat flux.
    x = np.arange(4) + 0.5
    h = 10.0
    # The lower face is in series with the single-sided FR-4 substrate.
    conductance = (h + 1 / (1 / h + 0.0016 / 0.3)) * (4e-3) ** 2
    errors = []
    for dt in [20, 10, 5]:
        tr = solve_transient_thermal_25d(
            [ThermalLayerSpec("Top", 35e-6, 1.0)],
            x,
            x,
            1.0,
            1.0,
            materials=ThermalMaterialProps(
                h_conv_top_w_per_m2k=h, h_conv_bottom_w_per_m2k=h, include_radiation=False
            ),
            initial_temp_c=45.0,
            ambient_temp_c=25.0,
            duration_s=100.0,
            dt_s=dt,
            record_snapshots=True,
        )
        capacity = (4e-3) ** 2 * (35e-6 * 3.45e6 + 1.6e-3 * 1.60e6)
        assert tr.total_heat_capacity_j_per_k == pytest.approx(capacity)
        exact = 25 + 20 * math.exp(-100 * conductance / capacity)
        errors.append(abs(tr.mean_temp_c[-1] - exact))
        released = dt * conductance * np.sum(tr.mean_temp_c[1:] - 25)
        assert released == pytest.approx(capacity * (45 - tr.mean_temp_c[-1]), rel=1e-5)
    assert errors[2] < 0.6 * errors[1] < 0.36 * errors[0]

def test_two_cell_heat_pulse_against_analytic_modes():
    """A manufactured FVM board, not a measurement: the unpowered cell peaks late."""
    from shapely.geometry import box

    from eprjphys.solvers.thermal_25d import HeatSourceSpec

    # Two 100-mm squares: C=.01*(.001+.001)*5e5=10 J/K each.
    # Lateral G=499*.001+1*.001=.5 W/K. The bottom film and FR4 are in series:
    # G_ambient=.01*(25+1/(.001+1/h_bottom))=.5 W/K. Edges are adiabatic.
    layer = ThermalLayerSpec("Top", .001, 1., k_cu_w_per_mk=499.,
                             k_diel_xy_w_per_mk=1., k_diel_z_w_per_mk=1.)
    mats = ThermalMaterialProps(h_conv_top_w_per_m2k=25.,
                                h_conv_bottom_w_per_m2k=1/(1/25-.001), include_radiation=False)
    heater = HeatSourceSpec("heater", "Top", box(20, 20, 80, 80), 1., uniform_component_area=True)

    def exact(t):
        # Sum/difference modes: decay rates .05/.15 per second; equal DC and AC forcing.
        def mode(rate):
            return 0.05/rate*(-np.expm1(-rate*np.minimum(t, 10)))*np.exp(-rate*np.maximum(t-10, 0))
        mean, diff = mode(.05), mode(.15)
        return np.stack((25+mean+diff, 25+mean-diff), axis=-1)

    errors = []
    for dt in (1., .25, .0625):
        tr = solve_transient_thermal_25d(
            [layer], np.array([50., 150.]), np.array([50.]), 100, 100,
            materials=mats, default_board_thickness_mm=1.,
            rho_cp_cu_j_per_m3k=5e5, rho_cp_fr4_j_per_m3k=5e5, heat_sources=[heater],
            power_scale=lambda t: float(t <= 10), duration_s=20., dt_s=dt,
            record_snapshots=True, top_n_hotspots=0,
        )
        t = tr.times_s[1:]
        temperatures = np.array([s.temperature_c.ravel() for s in tr.snapshots])
        assert tr.total_heat_capacity_j_per_k == pytest.approx(20.)
        errors.append(np.max(abs(temperatures-exact(t))))
        assert np.allclose(tr.device_board_temps_c["heater"][1:], temperatures[:, 0])
        stored = dt*sum(s.storage_heat_w for s in tr.snapshots)
        rejected = dt*sum(s.ambient_heat_w for s in tr.snapshots)
        assert 10. * np.sum(temperatures[-1]-25.) == pytest.approx(stored, abs=1e-8)
        assert stored+rejected == pytest.approx(10., abs=1e-7)
    assert errors[2] < .3*errors[1] < .09*errors[0]
    assert np.allclose(temperatures[t==10][0], [25.652426, 25.134513], atol=.0011, rtol=0)
    assert np.allclose(temperatures[-1], [25.296432, 25.180870], atol=.0005, rtol=0)
    cold_peak = np.argmax(temperatures[:, 1])
    assert t[cold_peak] == pytest.approx(16.802697, abs=dt)
    assert temperatures[cold_peak, 1] == pytest.approx(25.186681, abs=.0005)
    assert stored == pytest.approx(4.773024, abs=.0021)
    assert rejected == pytest.approx(5.226976, abs=.0021)


def test_crank_nicolson_second_order_rc_cooling():
    x = np.arange(4) + 0.5
    h = 10.0
    conductance = (h + 1 / (1 / h + 0.0016 / 0.3)) * (4e-3) ** 2
    capacity = (4e-3) ** 2 * (35e-6 * 3.45e6 + 1.6e-3 * 1.60e6)
    exact = 25.0 + 20.0 * math.exp(-100.0 * conductance / capacity)

    dts = [20.0, 10.0, 5.0]
    be_errors, cn_errors = [], []
    for dt in dts:
        for scheme, err_list in (("backward_euler", be_errors), ("crank_nicolson", cn_errors)):
            tr = solve_transient_thermal_25d(
                [ThermalLayerSpec("Top", 35e-6, 1.0)],
                x,
                x,
                1.0,
                1.0,
                materials=ThermalMaterialProps(
                    h_conv_top_w_per_m2k=h, h_conv_bottom_w_per_m2k=h, include_radiation=False
                ),
                initial_temp_c=45.0,
                ambient_temp_c=25.0,
                duration_s=100.0,
                dt_s=dt,
                time_scheme=scheme,
                record_snapshots=True,
            )
            assert len(tr.snapshots) == len(tr.times_s) - 1
            err_list.append(abs(float(tr.mean_temp_c[-1]) - exact))
            stored = dt * sum(s.storage_heat_w for s in tr.snapshots)
            rejected = dt * sum(s.ambient_heat_w for s in tr.snapshots)
            assert stored == pytest.approx(capacity * (float(tr.mean_temp_c[-1]) - 45.0), rel=1e-12)
            assert stored + rejected == pytest.approx(0.0, abs=1e-11)
            assert max(s.heat_balance_error_w for s in tr.snapshots) < 1e-12

    be_conv = evaluate_refinement_series(dts, be_errors)
    cn_conv = evaluate_refinement_series(dts, cn_errors)
    assert 0.90 <= be_conv.observed_order <= 1.10
    assert 1.85 <= cn_conv.observed_order <= 2.15
    assert cn_errors[-1] < 0.05 * be_errors[-1]


def test_crank_nicolson_second_order_two_cell_pulse():
    from shapely.geometry import box

    layer = ThermalLayerSpec(
        "Top", 0.001, 1.0, k_cu_w_per_mk=499.0, k_diel_xy_w_per_mk=1.0, k_diel_z_w_per_mk=1.0
    )
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=25.0,
        h_conv_bottom_w_per_m2k=1.0 / (1.0 / 25.0 - 0.001),
        include_radiation=False,
    )
    heater = HeatSourceSpec("heater", "Top", box(20, 20, 80, 80), 1.0, uniform_component_area=True)

    def exact(t):
        def mode(rate):
            return 0.05 / rate * (-np.expm1(-rate * np.minimum(t, 10.0))) * np.exp(
                -rate * np.maximum(t - 10.0, 0.0)
            )

        mean, diff = mode(0.05), mode(0.15)
        return np.stack((25.0 + mean + diff, 25.0 + mean - diff), axis=-1)

    dts = [1.0, 0.5, 0.25]
    cn_errors = []
    for dt in dts:
        tr = solve_transient_thermal_25d(
            [layer],
            np.array([50.0, 150.0]),
            np.array([50.0]),
            100.0,
            100.0,
            materials=mats,
            default_board_thickness_mm=1.0,
            rho_cp_cu_j_per_m3k=5e5,
            rho_cp_fr4_j_per_m3k=5e5,
            heat_sources=[heater],
            power_scale=lambda t: float(t <= 10.0),
            duration_s=20.0,
            dt_s=dt,
            time_scheme="crank_nicolson",
            record_snapshots=True,
            top_n_hotspots=0,
        )
        assert len(tr.snapshots) == len(tr.times_s) - 1
        temps = np.array([s.temperature_c.ravel() for s in tr.snapshots])
        cn_errors.append(float(np.max(np.abs(temps - exact(tr.times_s[1:])))))
        stored = dt * sum(s.storage_heat_w for s in tr.snapshots)
        rejected = dt * sum(s.ambient_heat_w for s in tr.snapshots)
        p_in = dt * sum(s.total_power_w for s in tr.snapshots)
        assert p_in == pytest.approx(10.0, rel=1e-12)
        assert stored + rejected == pytest.approx(10.0, abs=1e-10)
        assert max(s.heat_balance_error_w for s in tr.snapshots) < 1e-11

    cn_conv = evaluate_refinement_series(dts, cn_errors)
    assert 1.85 <= cn_conv.observed_order <= 2.15


def test_transient_joule_self_heating_against_analytic_ode():
    # Uniform 20 mm x 4 mm single-layer copper strip carrying constant current I.
    len_mm, width_mm = 20.0, 4.0
    t_cu_m = 35.0e-6
    t_diel_m = 1.6e-3
    h_top = 20.0
    h_bot = 20.0
    ambient_c = 25.0
    current_a = 15.0

    board = BoardGeometry(
        name="strip",
        outline=BoardOutline(((0.0, 0.0), (len_mm, 0.0), (len_mm, width_mm), (0.0, width_mm))),
        stackup=[StackupLayer("TopLayer", 0, "copper", t_cu_m, layer_id=1)],
        pads=[
            Pad("J1", "1", "VCC", "TopLayer", 0.5, 2.0, 1.0, width_mm),
            Pad("J2", "1", "VCC", "TopLayer", len_mm - 0.5, 2.0, 1.0, width_mm),
        ],
        polygons=[
            CopperPolygon(
                "VCC", "TopLayer", ((0.0, 0.0), (len_mm, 0.0), (len_mm, width_mm), (0.0, width_mm))
            )
        ],
        nets={"VCC": NetInfo("VCC", is_power=True)},
    )
    grid = BoardDiscretization(board, 1.0, max_grid_cells=10_000)
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=h_top,
        h_conv_bottom_w_per_m2k=h_bot,
        include_radiation=False,
    )
    fill = compute_board_thermal_copper_fill(
        board, ("TopLayer",), grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm, grid.dx_mm
    )
    a_board, _ = compute_board_outline_and_edge(
        board, grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm, grid.dx_mm
    )
    dc_cfg = dict(
        net="VCC",
        source_refs=["J1"],
        sink_refs=["J2"],
        v_source=5.0,
        total_current_a=current_a,
    )

    def build_model():
        return CachedThermalModel.from_specs(
            layers=[ThermalLayerSpec("TopLayer", t_cu_m, fill[0])],
            x_coords_mm=grid.x_coords_mm,
            y_coords_mm=grid.y_coords_mm,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            ambient_temp_c=ambient_c,
            materials=mats,
            default_board_thickness_mm=t_diel_m * 1e3,
            board_area_fraction=a_board,
            edge_perimeter_m=None,
            top_n_hotspots=0,
        )

    # Compute exact cold Joule power P0 from the discretized DCIR operator.
    rail_probe = CachedDCIRModel.from_board(
        board,
        **dc_cfg,
        dx_mm=grid.dx_mm,
        dy_mm=grid.dx_mm,
        discretization=grid,
    )
    p0_w = float(rail_probe.solve_with_temperature(ambient_c).joule_power_w)
    area_m2 = (len_mm * 1e-3) * (width_mm * 1e-3)
    cap_j_k = area_m2 * (t_cu_m * 3.45e6 + t_diel_m * 1.60e6)
    g_amb = area_m2 * (h_top + 1.0 / (1.0 / h_bot + t_diel_m / mats.k_fr4_z_w_per_mk))
    alpha_eff = CU_ALPHA_20C / (1.0 + CU_ALPHA_20C * (ambient_c - 20.0))
    rate_a = g_amb - p0_w * alpha_eff
    assert rate_a > 0.0

    data = {
        "transient": {"heat_s": 40.0, "cool_s": 0.0, "dt_s": 2.0},
        "time_scheme": "crank_nicolson",
    }
    res = playback(data, build_model, grid, ("TopLayer",), ambient_c, [], dc_cfg, board=board)
    assert res["devices"] == []
    assert res["joule_energy_j"] > 0.0
    assert res["provenance"]["governing_equation"] == "2.5D_FVM_ElectroThermal_Transient_PDE"
    assert res["provenance"]["conservation"]["passed"] is True

    # Compare board mean rise at t = 40 s against analytical copper self-heating ODE.
    times = np.asarray(res["times_s"], dtype=np.float64)
    field_end = np.asarray(res["fields"][-1][0]["temp_c"], dtype=np.float64).reshape(
        res["ny"], res["nx"]
    )
    mean_rise_sim = float(np.sum(field_end * a_board) / np.sum(a_board)) - ambient_c
    mean_rise_exact = (p0_w / rate_a) * (1.0 - math.exp(-rate_a * times[-1] / cap_j_k))
    rel_err = abs(mean_rise_sim - mean_rise_exact) / mean_rise_exact
    assert rel_err < 0.005  # < 0.5% vs analytical copper self-heating ODE

    e_in = res["energy"]["input_j"][-1]
    e_bal = abs(e_in - (res["energy"]["stored_j"][-1] + res["energy"]["rejected_j"][-1]))
    assert e_bal / e_in < 1e-4


def test_pwm_waveform_grid_and_playback():
    from shapely.geometry import box

    pwm_spec = dict(waveform="pwm", period_s=10.0, duty_cycle=0.4, cycles=3, dt_s=2.0)
    times = time_grid(pwm_spec)
    assert times == [
        0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 24.0, 26.0, 28.0, 30.0
    ]

    board = BoardGeometry(
        name="pwm",
        outline=BoardOutline(((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))),
        stackup=[StackupLayer("TopLayer", 0, "copper", 35e-6, layer_id=1)],
    )
    grid = BoardDiscretization(board, 2.5, max_grid_cells=1_000)
    heater = HeatSourceSpec(
        "U1", "TopLayer", box(3.0, 3.0, 7.0, 7.0), 1.5, uniform_component_area=True
    )

    def build_model():
        return CachedThermalModel.from_specs(
            layers=[ThermalLayerSpec("TopLayer", 35e-6, 0.5)],
            x_coords_mm=grid.x_coords_mm,
            y_coords_mm=grid.y_coords_mm,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            heat_sources=[heater],
            ambient_temp_c=25.0,
            top_n_hotspots=0,
        )

    res = playback(
        {
            "transient": pwm_spec,
            "time_scheme": "crank_nicolson",
            "time_step_check": True,
        },
        build_model,
        grid,
        ("TopLayer",),
        25.0,
        [heater],
        None,
    )
    expected_j = 1.5 * 10.0 * 0.4 * 3
    assert res["input_energy_j"] == pytest.approx(expected_j)
    assert res["energy"]["input_j"][-1] == pytest.approx(expected_j, rel=1e-8)
    assert len(res["fields"]) == len(times)
    assert res["time_step_check"]["checked"] is True
    assert res["time_step_check"]["dt_half_s"] == 1.0
    assert res["provenance"]["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
    e_in = res["energy"]["input_j"][-1]
    e_bal = abs(e_in - (res["energy"]["stored_j"][-1] + res["energy"]["rejected_j"][-1]))
    assert e_bal / e_in < 1e-4


def test_package_transient_capacitance_tj_lag():
    from shapely.geometry import box

    board = BoardGeometry(
        name="pkg",
        outline=BoardOutline(((0.0, 0.0), (12.0, 0.0), (12.0, 12.0), (0.0, 12.0))),
        stackup=[StackupLayer("TopLayer", 0, "copper", 35e-6, layer_id=1)],
    )
    grid = BoardDiscretization(board, 2.0, max_grid_cells=1_000)
    dev = HeatSourceSpec(
        "U1",
        "TopLayer",
        box(4.0, 4.0, 8.0, 8.0),
        1.0,
        theta_jb_c_per_w=25.0,
        theta_jc_c_per_w=40.0,
        body_area_mm2=25.0,
    )

    def build_model():
        return CachedThermalModel.from_specs(
            layers=[ThermalLayerSpec("TopLayer", 35e-6, 0.5)],
            x_coords_mm=grid.x_coords_mm,
            y_coords_mm=grid.y_coords_mm,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            heat_sources=[dev],
            ambient_temp_c=25.0,
            top_n_hotspots=0,
        )

    base_req = {"transient": {"heat_s": 5.0, "cool_s": 5.0, "dt_s": 1.0}}
    no_cap = playback(base_req, build_model, grid, ("TopLayer",), 25.0, [dev], None)
    with_cap = playback(
        {**base_req, "junction_capacitance_j_per_k": 0.25},
        build_model,
        grid,
        ("TopLayer",),
        25.0,
        [dev],
        None,
    )
    est_cap = playback(
        {**base_req, "estimate_pkg_capacitance": True},
        build_model,
        grid,
        ("TopLayer",),
        25.0,
        [dev],
        None,
    )
    tj_0 = no_cap["devices"][0]["junction_temp_c"]
    tj_c = with_cap["devices"][0]["junction_temp_c"]
    # At switch-off (idx=5, t=5s), thermal capacitance keeps Tj lower during heating
    # and warmer during cooling (idx=10, t=10s).
    assert tj_c[5] < tj_0[5] - 1.0
    assert tj_c[-1] > tj_0[-1] + 0.1
    assert with_cap["pkg_capacitance_basis"] == "explicit"
    assert est_cap["pkg_capacitance_basis"] == "empirical"
    assert est_cap["provenance"]["confidence_level"] == "screen_only"
    assert est_cap["devices"][0]["junction_temp_c"][5] < tj_0[5]


def test_demo_board_joule_only_and_loop_gnd_playback():
    board = load_board(demo_board_path())
    grid = BoardDiscretization(board, 1.0, max_grid_cells=50_000)
    layer_names = tuple(ly.name for ly in board.copper_layers())
    fill = compute_board_thermal_copper_fill(
        board, layer_names, grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm, grid.dx_mm
    )
    a_board, edge_perim = compute_board_outline_and_edge(
        board, grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm, grid.dx_mm
    )
    from eprjphys.core.ir import copper_layer_z_mm

    z_map = copper_layer_z_mm(board)
    layers = [
        ThermalLayerSpec(ly.name, ly.thickness_m, fill[i], z_mm=z_map[ly.name])
        for i, ly in enumerate(board.copper_layers())
    ]

    def build_model():
        return CachedThermalModel.from_specs(
            layers=layers,
            x_coords_mm=grid.x_coords_mm,
            y_coords_mm=grid.y_coords_mm,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            ambient_temp_c=25.0,
            board_area_fraction=a_board,
            edge_perimeter_m=edge_perim,
            top_n_hotspots=0,
        )

    from eprjphys.core.intent import draft_power_intent_from_board

    intent = draft_power_intent_from_board(board)
    rail = intent.rails[0]
    dc_cfg = dict(
        net=rail.net,
        source_refs=list(rail.source_refs),
        sink_refs=list(rail.load_refs),
        v_source=rail.nominal_voltage_v or 5.0,
        total_current_a=2.0,
        include_loop_gnd=True,
    )
    res = playback(
        {
            "transient": {"heat_s": 4.0, "cool_s": 2.0, "dt_s": 2.0},
            "time_scheme": "crank_nicolson",
        },
        build_model,
        grid,
        layer_names,
        25.0,
        [],
        dc_cfg,
        board=board,
    )
    assert res["devices"] == []
    assert res["joule_energy_j"] > 0.0
    assert res["ground_joule_energy_j"] > 0.0
    assert res["peak_temp_c"][2] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True

    # Also verify thermal_study.thermal_trial forwards board=board for Joule-only transient.
    from eprjphys.server.thermal_study import thermal_trial

    trial_res = thermal_trial(
        board,
        {
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "devices": [],
            "transient": {"heat_s": 4.0, "cool_s": 2.0, "dt_s": 2.0},
            "time_scheme": "crank_nicolson",
            "joule": True,
        },
        lambda dx: BoardDiscretization(board, dx, max_grid_cells=50_000),
        dc=dc_cfg,
    )
    assert trial_res["devices"] == []
    assert trial_res["joule_energy_j"] == pytest.approx(res["joule_energy_j"], rel=5e-3)
    assert trial_res["ground_joule_energy_j"] > 0.0
    assert trial_res["peak_temp_c"][2] > 25.0
    assert trial_res["provenance"]["conservation"]["passed"] is True


@pytest.mark.parametrize(
    "bad_pwm",
    [
        dict(waveform="pwm", period_s=10, duty_cycle=0.0, cycles=2, dt_s=1),
        dict(waveform="pwm", period_s=10, duty_cycle=1.2, cycles=2, dt_s=1),
        dict(waveform="pwm", period_s=10, duty_cycle=0.5, cycles=0, dt_s=1),
        dict(waveform="pwm", period_s=10, duty_cycle=0.5, cycles=True, dt_s=1),
        dict(waveform="pwm", period_s=10, duty_cycle=0.5, cycles=121, dt_s=1),
        dict(waveform="pwm", period_s=10, duty_cycle=0.5, cycles=20, dt_s=0.5),
    ],
)
def test_invalid_pwm_specs(bad_pwm):
    with pytest.raises(ValueError):
        time_grid(bad_pwm)


def test_transient_invalid_options_and_performance():
    from shapely.geometry import box

    # 100-step CN solve on 2 layers x 50 x 50 = 5,000 cells must finish well under 5 s.
    x = np.arange(50) + 0.5
    y = np.arange(50) + 0.5
    heater = HeatSourceSpec(
        "U1", "Top", box(20.0, 20.0, 30.0, 30.0), 1.0, uniform_component_area=True
    )
    model = CachedThermalModel.from_specs(
        layers=[
            ThermalLayerSpec("Top", 35e-6, 0.5, z_mm=0.0),
            ThermalLayerSpec("Bot", 35e-6, 0.5, z_mm=1.6),
        ],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[heater],
        ambient_temp_c=25.0,
        top_n_hotspots=0,
    )
    t0 = time.perf_counter()
    tr = model.solve_transient(
        duration_s=10.0,
        n_steps=100,
        time_scheme="crank_nicolson",
        record_snapshots=False,
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0
    assert len(tr.times_s) == 101

    with pytest.raises(ValueError):
        model.solve_transient(duration_s=1.0, dt_s=0.5, time_scheme="invalid_scheme")
    with pytest.raises(ValueError):
        model.solve_transient(duration_s=1.0, dt_s=0.5, junction_capacitance_j_per_k=-0.1)
    with pytest.raises(ValueError):
        playback(
            {"transient": {"heat_s": 2.0, "cool_s": 0.0, "dt_s": 1.0}, "mesh_check": True},
            lambda: model,
            type("G", (), {"x_coords_mm": x, "y_coords_mm": y, "dx_mm": 1.0})(),
            ("Top", "Bot"),
            25.0,
            [heater],
            None,
        )
    with pytest.raises(ValueError):
        playback(
            {"transient": {"heat_s": 2.0, "cool_s": 0.0, "dt_s": 1.0}},
            lambda: model,
            type("G", (), {"x_coords_mm": x, "y_coords_mm": y, "dx_mm": 1.0})(),
            ("Top", "Bot"),
            25.0,
            [],
            {"net": "VCC"},
            board=None,
        )

