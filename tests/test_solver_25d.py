"""Tests for 2.5D DC IR-Drop, via current-carrying check, and 2.5D electro-thermal solvers."""

from __future__ import annotations

import math

import numpy as np
import pytest
from shapely.geometry import LineString, Polygon, box

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, TraceSegment, Via
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.solvers.analytical import trace_ir_drop_and_power, via_barrel_resistance_ohm
from eprjphys.solvers.dc_ir_25d import (
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    solve_coupled_electro_thermal_25d,
    solve_coupled_electro_thermal_from_board,
    solve_thermal_25d,
)
from eprjphys.solvers.via_check import ViaLoadSpec, check_via_currents


def test_25d_matches_analytical_1oz_straight_trace() -> None:
    length_mm = 50.0
    width_mm = 2.0
    dx_mm = 0.25
    dy_mm = 0.25
    thickness_m = oz_to_m(1.0)
    current_a = 3.0

    # Place source/sink at the outer edges of a 50 mm x 2 mm strip.
    layer = LayerCopperSpec(
        name="TopLayer",
        thickness_m=thickness_m,
        polygons=[box(0.0, 0.0, length_mm, width_mm)],
    )
    src = TerminalSpec(
        name="SRC",
        layer="TopLayer",
        region=LineString([(0.0, 0.0), (0.0, width_mm)]),
        voltage_v=3.3,
    )
    snk = TerminalSpec(
        name="SNK",
        layer="TopLayer",
        region=LineString([(length_mm, 0.0), (length_mm, width_mm)]),
        current_a=current_a,
    )

    res = solve_dc_ir_25d(
        layers=[layer],
        sources=[src],
        sinks=[snk],
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        temp_c=25.0,
    )

    # Exact center-to-center distance between col 0 and col nx-1 is (nx - 1) * dx_mm.
    eff_len_m = mm_to_m((len(res.x_coords_mm) - 1) * dx_mm)
    exact_eff = trace_ir_drop_and_power(eff_len_m, mm_to_m(width_mm), thickness_m, current_a, 25.0)
    exact_nom = trace_ir_drop_and_power(
        mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a, 25.0
    )

    assert math.isclose(res.effective_resistance_ohm, exact_eff.resistance_ohm, rel_tol=1e-6)
    assert math.isclose(res.sink_avg_ir_drop_v, exact_eff.voltage_drop_v, rel_tol=1e-6)
    assert math.isclose(res.joule_power_w, exact_eff.joule_power_w, rel_tol=1e-6)
    assert math.isclose(
        res.peak_current_density_a_per_mm2, exact_eff.current_density_a_per_mm2, rel_tol=1e-4
    )
    # Also within 1% of nominal length without half-cell adjustment.
    assert math.isclose(res.effective_resistance_ohm, exact_nom.resistance_ohm, rel_tol=1e-2)
    # Global KCL & energy conservation invariants.
    assert math.isclose(res.source_current_a, current_a, rel_tol=1e-8)
    assert math.isclose(float(np.sum(res.joule_power_map_w)), res.joule_power_w, rel_tol=1e-10)
    assert res.island_count == 0
    assert res.island_cell_count == 0


def test_2layer_via_transfer_conservation_and_parallel_sharing() -> None:
    thickness_m = oz_to_m(1.0)
    current_a = 4.0
    dx_mm = 0.5
    dy_mm = 0.5
    board_thick_mm = 1.6

    # Top trace [0..20] x [0..4], Bottom trace [18..40] x [0..4] overlapping on x in [18..20].
    layers = [
        {
            "name": "TopLayer",
            "thickness_m": thickness_m,
            "polygons": [box(0.0, 0.0, 20.0, 4.0)],
            "z_mm": 0.0,
        },
        {
            "name": "BottomLayer",
            "thickness_m": thickness_m,
            "polygons": [box(18.0, 0.0, 40.0, 4.0)],
            "z_mm": board_thick_mm,
        },
    ]
    sources = [
        TerminalSpec(
            name="VRM",
            layer="TopLayer",
            region=LineString([(0.0, 0.0), (0.0, 4.0)]),
            voltage_v=5.0,
        )
    ]
    sinks = [
        TerminalSpec(
            name="LOAD",
            layer="BottomLayer",
            region=LineString([(40.0, 0.0), (40.0, 4.0)]),
            current_a=current_a,
        )
    ]

    single_via = [
        ViaSpec(
            via_id="V_SINGLE",
            x_mm=19.0,
            y_mm=2.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            plating_m=20.0e-6,
            net="5V",
        )
    ]
    res_single = solve_dc_ir_25d(
        layers=layers,
        sources=sources,
        sinks=sinks,
        vias=single_via,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        temp_c=25.0,
    )

    # BottomLayer is fed exclusively through V_SINGLE, so it is NOT a floating island.
    assert res_single.island_count == 0
    assert len(res_single.via_currents) == 1
    assert res_single.via_currents[0].connected is True
    # Exact Kirchhoff conservation across the layer transition.
    assert math.isclose(res_single.via_currents[0].current_a, current_a, rel_tol=1e-8)
    assert math.isclose(res_single.source_current_a, current_a, rel_tol=1e-8)
    assert math.isclose(
        float(np.sum(res_single.joule_power_map_w)), res_single.joule_power_w, rel_tol=1e-10
    )

    expected_r_via = via_barrel_resistance_ohm(
        drill_diam_m=mm_to_m(0.3),
        plating_thickness_m=20.0e-6,
        barrel_length_m=mm_to_m(board_thick_mm),
        temp_c=25.0,
    )
    assert math.isclose(res_single.via_currents[0].resistance_ohm, expected_r_via, rel_tol=1e-9)

    # Now place 4 symmetric parallel vias across y = 0.5, 1.5, 2.5, 3.5 at x = 19.0.
    parallel_vias = [
        ViaSpec(
            via_id=f"V{i + 1}",
            x_mm=19.0,
            y_mm=0.5 + i * 1.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            plating_m=20.0e-6,
            net="5V",
        )
        for i in range(4)
    ]
    res_par = solve_dc_ir_25d(
        layers=layers,
        sources=sources,
        sinks=sinks,
        vias=parallel_vias,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        temp_c=25.0,
    )

    total_via_i = sum(v.current_a for v in res_par.via_currents)
    assert math.isclose(total_via_i, current_a, rel_tol=1e-8)
    for v_res in res_par.via_currents:
        assert math.isclose(v_res.current_a, current_a / 4.0, rel_tol=0.05)
    assert res_par.effective_resistance_ohm < res_single.effective_resistance_ohm
    assert res_par.max_ir_drop_v < res_single.max_ir_drop_v


def test_antipad_neckdown_dirty_polygon_and_floating_island() -> None:
    thickness_m = oz_to_m(1.0)
    dx_mm = 0.5
    dy_mm = 0.5

    # Dirty self-intersecting bowtie polygon (cleaned by make_valid) plus 2 floating islands.
    dirty_bowtie = Polygon([(2.0, 2.0), (5.0, 5.0), (5.0, 2.0), (2.0, 5.0)])
    assert not dirty_bowtie.is_valid

    plane = box(0.0, 0.0, 30.0, 10.0)
    island_1 = box(14.0, 12.0, 17.0, 14.0)
    island_2 = box(22.0, 12.0, 25.0, 14.0)

    # Row of antipads at x = 15 mm choking copper down to a narrow ~2 mm neck near y in [4..6].
    antipads = [
        (15.0, 1.5, 2.0),
        (15.0, 8.5, 2.0),
    ]

    src = [
        TerminalSpec(
            name="SRC",
            layer="TopLayer",
            region=LineString([(0.0, 0.0), (0.0, 10.0)]),
            voltage_v=3.3,
        )
    ]
    snk = [
        TerminalSpec(
            name="SNK",
            layer="TopLayer",
            region=LineString([(30.0, 0.0), (30.0, 10.0)]),
            current_a=5.0,
        )
    ]

    res_clean = solve_dc_ir_25d(
        layers=[LayerCopperSpec("TopLayer", thickness_m, polygons=[plane])],
        sources=src,
        sinks=snk,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
    )
    res_notched = solve_dc_ir_25d(
        layers=[
            LayerCopperSpec(
                "TopLayer",
                thickness_m,
                polygons=[plane, dirty_bowtie, island_1, island_2],
                antipads=antipads,
            )
        ],
        sources=src,
        sinks=snk,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        top_n_hotspots=5,
    )

    assert res_notched.island_count == 2
    assert res_notched.island_cell_count > 0
    assert res_notched.effective_resistance_ohm > res_clean.effective_resistance_ohm
    assert (
        res_notched.peak_current_density_a_per_mm2
        > res_clean.peak_current_density_a_per_mm2 * 1.4
    )
    assert len(res_notched.hotspots) >= 1
    top_spot = res_notched.hotspots[0]
    assert top_spot.rank == 1
    assert 12.0 <= top_spot.x_mm <= 18.0


def test_pyamg_matches_spsolve_and_memory_guard() -> None:
    pytest.importorskip("pyamg")
    thickness_m = oz_to_m(1.0)
    layers = [
        LayerCopperSpec("TopLayer", thickness_m, polygons=[box(0.0, 0.0, 20.0, 8.0)], z_mm=0.0),
        LayerCopperSpec("BottomLayer", thickness_m, polygons=[box(0.0, 0.0, 20.0, 8.0)], z_mm=1.6),
    ]
    vias = [
        ViaSpec(
            x_mm=10.0,
            y_mm=4.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
    ]
    src = [TerminalSpec("SRC", "TopLayer", LineString([(0.0, 0.0), (0.0, 8.0)]), voltage_v=3.3)]
    snk = [
        TerminalSpec("SNK", "BottomLayer", LineString([(20.0, 0.0), (20.0, 8.0)]), current_a=3.0)
    ]

    res_direct = solve_dc_ir_25d(
        layers=layers, sources=src, sinks=snk, vias=vias, dx_mm=0.5, dy_mm=0.5, solver="spsolve"
    )
    res_amg = solve_dc_ir_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        solver="pyamg",
        amg_threshold=1,
    )

    assert res_amg.solver_used == "pyamg"
    assert res_amg.residual_norm < 1e-8
    assert math.isclose(
        res_amg.effective_resistance_ohm, res_direct.effective_resistance_ohm, rel_tol=1e-6
    )
    assert np.allclose(
        res_amg.voltage_v[res_amg.active_mask],
        res_direct.voltage_v[res_direct.active_mask],
        rtol=1e-6,
        atol=1e-7,
    )

    # Memory guard must block oversized grids unless auto_coarsen=True.
    with pytest.raises(ValueError, match="max_grid_cells"):
        solve_dc_ir_25d(
            layers=layers,
            sources=src,
            sinks=snk,
            vias=vias,
            dx_mm=0.1,
            dy_mm=0.1,
            max_grid_cells=500,
            auto_coarsen=False,
        )

    res_coarse = solve_dc_ir_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        dx_mm=0.1,
        dy_mm=0.1,
        max_grid_cells=500,
        auto_coarsen=True,
    )
    assert res_coarse.copper_mask.size <= 500


def test_via_check_overload_top_n_ranking() -> None:
    vias = [
        ViaLoadSpec(via_id="V_OK", current_a=0.35, drill_mm=0.3, x_mm=1.0, y_mm=1.0, net="3V3"),
        ViaLoadSpec(via_id="V_WARN", current_a=1.05, drill_mm=0.3, x_mm=2.0, y_mm=2.0, net="3V3"),
        ViaLoadSpec(via_id="V_HOT_POS", current_a=3.80, drill_mm=0.3, x_mm=3.0, y_mm=3.0, net="5V"),
        ViaLoadSpec(
            via_id="V_HOT_NEG", current_a=-2.90, drill_mm=0.3, x_mm=4.0, y_mm=4.0, net="5V"
        ),
        ViaLoadSpec(
            via_id="V_TINY_DRILL", current_a=2.10, drill_mm=0.2, x_mm=5.0, y_mm=5.0, net="1V8"
        ),
    ]

    report = check_via_currents(vias, target_temp_rise_c=10.0, top_n=3)

    assert report.passed is False
    assert report.total_vias == 5
    assert report.overloaded_count == 3
    assert report.warning_count == 1
    assert len(report.top_overloaded) == 3

    # Top-ranked via must be V_HOT_POS, and signed negative current must be ranked by |I|.
    assert report.top_overloaded[0].via_id == "V_HOT_POS"
    assert report.top_overloaded[0].status == "OVERLOAD"
    assert report.top_overloaded[0].recommended_additional_vias >= 3
    assert "parallel current via" in report.top_overloaded[0].recommendation
    # Monotonic descending utilization across all assessments.
    utils = [a.utilization for a in report.assessments]
    assert utils == sorted(utils, reverse=True)
    # Negative current preserved as signed, magnitude positive.
    neg_item = next(a for a in report.assessments if a.via_id == "V_HOT_NEG")
    assert neg_item.current_a < 0.0
    assert math.isclose(neg_item.abs_current_a, 2.90, rel_tol=1e-9)
    assert neg_item.status == "OVERLOAD"
    assert neg_item.estimated_temp_rise_c > 30.0


def test_thermal_25d_via_array_lowers_peak_temperature() -> None:
    dx_mm = 1.0
    dy_mm = 1.0
    nx, ny = 40, 40
    x_coords = (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    y_coords = (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm

    # Top layer has a 6x6 mm thermal pad under a 2.5 W QFN package; Bottom is full GND plane.
    top_fill = np.full((ny, nx), 0.1, dtype=np.float64)
    top_fill[17:23, 17:23] = 1.0
    bot_fill = np.ones((ny, nx), dtype=np.float64)

    layers = [
        ThermalLayerSpec("TopLayer", oz_to_m(1.0), copper_fill=top_fill, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", oz_to_m(1.0), copper_fill=bot_fill, z_mm=1.6),
    ]
    qfn_source = [
        HeatSourceSpec(name="U_QFN", layer="TopLayer", region=(20.0, 20.0, 4.0, 4.0), power_w=2.5)
    ]
    mats = ThermalMaterialProps()

    res_no_vias = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=qfn_source,
        thermal_vias=(),
        ambient_temp_c=25.0,
        materials=mats,
    )

    # Add a 3x3 array of 0.3 mm drill thermal vias under the QFN exposed pad.
    via_array = [
        ThermalViaSpec(
            x_mm=18.5 + ix * 1.5,
            y_mm=18.5 + iy * 1.5,
            drill_mm=0.3,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            plating_m=20.0e-6,
        )
        for ix in range(3)
        for iy in range(3)
    ]
    res_with_vias = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x_coords,
        y_coords_mm=y_coords,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        heat_sources=qfn_source,
        thermal_vias=via_array,
        ambient_temp_c=25.0,
        materials=mats,
    )

    # Adding thermal vias must significantly reduce TopLayer peak temp and reduce top-bottom delta.
    assert res_with_vias.peak_temp_c < res_no_vias.peak_temp_c - 5.0
    top_bot_gap_no = float(
        np.max(res_no_vias.layer_temperature("TopLayer"))
        - np.max(res_no_vias.layer_temperature("BottomLayer"))
    )
    top_bot_gap_vias = float(
        np.max(res_with_vias.layer_temperature("TopLayer"))
        - np.max(res_with_vias.layer_temperature("BottomLayer"))
    )
    assert top_bot_gap_vias < top_bot_gap_no * 0.6
    assert res_with_vias.hotspots[0].layer == "TopLayer"
    assert 17.0 <= res_with_vias.hotspots[0].x_mm <= 23.0


def test_coupled_electro_thermal_25d_convergence_and_runaway() -> None:
    thickness_m = oz_to_m(1.0)
    layers = [
        LayerCopperSpec("TopLayer", thickness_m, polygons=[box(0.0, 0.0, 30.0, 2.0)], z_mm=0.0),
        LayerCopperSpec("BottomLayer", thickness_m, polygons=[box(0.0, 0.0, 30.0, 2.0)], z_mm=1.6),
    ]
    vias = [
        ViaSpec(
            via_id="V1",
            x_mm=15.0,
            y_mm=1.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            net="VDD",
        )
    ]
    src = [TerminalSpec("SRC", "TopLayer", LineString([(0.0, 0.0), (0.0, 2.0)]), voltage_v=3.3)]
    snk = [
        TerminalSpec("SNK", "BottomLayer", LineString([(30.0, 0.0), (30.0, 2.0)]), current_a=4.5)
    ]
    dev_heat = [HeatSourceSpec("U_REG", "TopLayer", (15.0, 1.0, 3.0, 2.0), power_w=0.6)]

    cold = solve_dc_ir_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        temp_c=25.0,
    )
    coupled = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=snk,
        vias=vias,
        heat_sources=dev_heat,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        ambient_temp_c=25.0,
        damping=0.7,
        tol_c=1e-2,
    )

    assert coupled.converged is True
    assert coupled.thermal_runaway_risk is False
    assert coupled.iterations >= 2
    assert coupled.peak_temp_c > 45.0
    # Positive copper tempco must increase IR-drop & Joule heating vs cold 25 C solve.
    assert coupled.final_ir_result.max_ir_drop_v > cold.max_ir_drop_v
    assert coupled.final_ir_result.joule_power_w > cold.joule_power_w
    assert coupled.via_check.total_vias == 1
    assert coupled.via_check.overloaded_count == 1
    assert coupled.trace[-1].max_delta_t_c <= 1e-2

    # Extreme current must trigger thermal runaway guard cleanly.
    extreme_snk = [
        TerminalSpec("SNK", "BottomLayer", LineString([(30.0, 0.0), (30.0, 2.0)]), current_a=40.0)
    ]
    runaway = solve_coupled_electro_thermal_25d(
        layers=layers,
        sources=src,
        sinks=extreme_snk,
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(-5.0, -5.0, 35.0, 7.0),
        ambient_temp_c=25.0,
        max_safe_temp_c=200.0,
    )
    assert runaway.converged is False
    assert runaway.thermal_runaway_risk is True


def test_solve_dc_ir_and_coupled_from_board_geometry() -> None:
    board = BoardGeometry(
        name="synthetic_4layer_buck",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("Prepreg1", 2, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("Inner1_PWR", 3, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 4, "dielectric", mm_to_m(1.1), "FR4"),
            StackupLayer("BottomLayer", 5, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            CopperPolygon(
                net="VDD_3V3",
                layer="Inner1_PWR",
                exterior_mm=((2.0, 0.0), (28.0, 0.0), (28.0, 8.0), (2.0, 8.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (30.0, 0.0), (30.0, 8.0), (0.0, 8.0)),
            ),
        ],
        traces=[
            TraceSegment("VDD_3V3", "TopLayer", (2.0, 4.0), (6.0, 4.0), width_mm=2.0),
            TraceSegment("VDD_3V3", "TopLayer", (24.0, 4.0), (28.0, 4.0), width_mm=2.0),
        ],
        vias=[
            Via("VDD_3V3", 5.5, 4.0, 0.3, 0.6, "TopLayer", "Inner1_PWR"),
            Via("VDD_3V3", 24.5, 4.0, 0.3, 0.6, "TopLayer", "Inner1_PWR"),
            # Foreign-net via punching an antipad through Inner1_PWR at (15, 4).
            Via("GND", 15.0, 4.0, 0.4, 0.8, "TopLayer", "BottomLayer"),
        ],
        pads=[
            Pad("U1", "1", "VDD_3V3", "TopLayer", 2.0, 4.0, 1.5, 2.0),
            Pad("U2", "1", "VDD_3V3", "TopLayer", 28.0, 4.0, 1.5, 2.0),
        ],
    )

    ir_res = solve_dc_ir_from_board(
        board,
        net="VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.5,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert ir_res.island_count == 0
    assert math.isclose(ir_res.source_current_a, 2.5, rel_tol=1e-7)
    assert len(ir_res.via_currents) == 2
    assert math.isclose(abs(ir_res.via_currents[0].current_a), 2.5, rel_tol=1e-6)
    assert math.isclose(abs(ir_res.via_currents[1].current_a), 2.5, rel_tol=1e-6)
    # Foreign-net via antipad carved a cutout at (15, 4) on Inner1_PWR.
    c_ap = int(np.argmin(np.abs(ir_res.x_coords_mm - 15.0)))
    r_ap = int(np.argmin(np.abs(ir_res.y_coords_mm - 4.0)))
    inner_idx = ir_res.layer_names.index("Inner1_PWR")
    # Cut cells keep the copper corners outside the r=0.5 mm antipad and carve the hole
    # exactly, leaving ~22% copper area in this 0.5 mm cell (vs 100% uncarved).
    assert ir_res.conductance_scale[inner_idx, r_ap, c_ap] < 0.25

    coupled = solve_coupled_electro_thermal_from_board(
        board,
        net="VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.5,
        heat_sources=[HeatSourceSpec("U2", "TopLayer", (28.0, 4.0, 2.0, 2.0), power_w=0.8)],
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert coupled.converged is True
    assert coupled.peak_temp_c > 35.0
    assert coupled.final_ir_result.max_ir_drop_v > ir_res.max_ir_drop_v


def test_subcell_smd_pad_and_thin_diagonal_trace_alongside_large_pour() -> None:
    """Regression: sub-cell 0402 pads and thin 45-deg traces survive at dx=1.0 mm with a pour."""
    board = BoardGeometry(
        name="subcell_pad_and_thin_trace",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 2, "dielectric", mm_to_m(1.6), "FR4"),
            StackupLayer("BottomLayer", 3, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            # Large copper pour covering x=[0..10], y=[0..10] on TopLayer.
            CopperPolygon(
                net="VDD_1V8",
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)),
            ),
        ],
        traces=[
            # Thin 0.15 mm horizontal + 45-degree trace escaping from pour to a 0402 pad.
            TraceSegment("VDD_1V8", "TopLayer", (10.0, 5.05), (15.0, 5.05), width_mm=0.15),
            TraceSegment("VDD_1V8", "TopLayer", (15.0, 5.05), (20.05, 10.1), width_mm=0.15),
        ],
        pads=[
            # Large VRM pad on the pour.
            Pad("U1", "1", "VDD_1V8", "TopLayer", 2.0, 5.0, 2.0, 2.0),
            # Sub-cell 0402 pad (0.4 x 0.4 mm) intentionally offset away from cell centers (dx=1).
            Pad("U2", "1", "VDD_1V8", "TopLayer", 20.05, 10.1, 0.4, 0.4),
            # Isolated DNP pad (unrouted) for ignore_disconnected_sinks testing.
            Pad("U3", "1", "VDD_1V8", "TopLayer", 24.0, 2.0, 0.4, 0.4),
        ],
    )

    # Connected sub-cell pad + thin 45-deg trace must solve cleanly at coarse dx=dy=1.0 mm.
    res = solve_dc_ir_from_board(
        board,
        net="VDD_1V8",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=1.8,
        total_current_a=0.5,
        dx_mm=1.0,
        dy_mm=1.0,
    )
    assert math.isclose(res.source_current_a, 0.5, rel_tol=1e-7)
    assert math.isclose(res.total_current_a, 0.5, rel_tol=1e-7)
    assert res.max_ir_drop_v > 0.0

    # Strict mode raises when disconnected DNP pad U3 is included in sink_refs.
    with pytest.raises(ValueError, match="disconnected"):
        solve_dc_ir_from_board(
            board,
            net="VDD_1V8",
            source_refs=["U1"],
            sink_refs=["U2", "U3"],
            v_source=1.8,
            total_current_a=0.5,
            dx_mm=1.0,
            dy_mm=1.0,
            ignore_disconnected_sinks=False,
        )

    # Permissive mode skips U3 cleanly and conserves full 0.5 A on connected U2.
    res_skip = solve_dc_ir_from_board(
        board,
        net="VDD_1V8",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=1.8,
        total_current_a=0.5,
        dx_mm=1.0,
        dy_mm=1.0,
        ignore_disconnected_sinks=True,
    )
    assert res_skip.skipped_sinks == ("U3.1",)
    assert math.isclose(res_skip.source_current_a, 0.5, rel_tol=1e-7)
    assert math.isclose(res_skip.total_current_a, 0.5, rel_tol=1e-7)

