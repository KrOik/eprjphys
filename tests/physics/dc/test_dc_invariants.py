"""DC IR-drop analytical, unit, copper-alpha, ROI conservation, and fast cut-cell invariants."""

from __future__ import annotations

import inspect
import math

import numpy as np
import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import (
    CU_ALPHA_20C,
    epcb2_poured_units_to_mm,
    epcb2_units_to_mm,
    mil_to_mm,
    mm_to_m,
    oz_to_m,
)
from eprjphys.pipeline import run_integrity
from eprjphys.solvers import (
    IPC2152_TEST_BOARD_PROPS,
    IPC2152_TEST_BOARD_THICKNESS_MM,
    HeatSourceSpec,
    RoiRefinementResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ViaCurrentResult,
    ViaLoadSpec,
    check_via_currents,
    copper_resistivity,
    ipc2152_approx_current_a,
    refine_dc_ir_hotspot_roi,
    solve_dc_ir_from_board,
    solve_thermal_25d,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers import dc_ir_25d as dc_ir_25d_module
from eprjphys.solvers.analytical import (
    trace_ir_drop_and_power,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import (
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
)
from eprjphys.solvers.dc_ir_core import (
    CachedDCIRModel,
)
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.mesh_25d import CopperMesh

pytestmark = pytest.mark.analytical


# ===========================================================================
# Source: test_dc_ir_analytical.py
# ===========================================================================


def test_fvm_matches_analytical_1oz_straight_trace() -> None:
    nx, ny = 51, 5
    length_m = mm_to_m(50.0)
    width_m = mm_to_m(2.0)
    thickness_m = oz_to_m(1.0)
    current_a = 3.0

    dx_m = length_m / (nx - 1)
    dy_m = width_m / ny

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(length_m, width_m, thickness_m, current_a, temp_c=25.0)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)

    assert math.isclose(fvm.sink_avg_ir_drop_v, exact.voltage_drop_v, rel_tol=1e-6)
    assert math.isclose(fvm.effective_resistance_ohm, exact.resistance_ohm, rel_tol=1e-6)
    assert math.isclose(fvm.joule_power_w, exact.joule_power_w, rel_tol=1e-6)
    assert math.isclose(
        fvm.peak_current_density_a_per_mm2,
        exact.current_density_a_per_mm2,
        rel_tol=1e-4,
    )
    assert fvm.island_cell_count == 0


def test_copper_neckdown_and_floating_island_detection() -> None:
    ny, nx = 9, 21
    dx_m = dy_m = mm_to_m(0.5)
    thickness_m = oz_to_m(1.0)

    uniform = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(uniform)
    snk = np.zeros_like(uniform)
    src[:, 0] = True
    snk[:, -1] = True

    # Carve antipad-like cutout in the middle to create local neckdown + a detached copper island.
    notched = uniform.copy()
    notched[0:6, 9:12] = False  # leaves only rows 6..8 (3 cells wide) as neckdown
    notched[1:4, 10] = True  # isolated copper island inside the cutout (3 cells)

    res_uniform = solve_dc_ir_grid(uniform, dx_m, dy_m, thickness_m, src, snk, current_a=2.0)
    res_notched = solve_dc_ir_grid(notched, dx_m, dy_m, thickness_m, src, snk, current_a=2.0)

    assert res_notched.island_cell_count == 3
    assert res_notched.effective_resistance_ohm > res_uniform.effective_resistance_ohm
    assert (
        res_notched.peak_current_density_a_per_mm2
        > res_uniform.peak_current_density_a_per_mm2 * 1.8
    )


def test_coupled_electro_thermal_temperature_drift() -> None:
    nx, ny = 41, 4
    dx_m = mm_to_m(40.0) / (nx - 1)
    dy_m = mm_to_m(1.5) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    cold = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a=4.0, temp_c=25.0)
    coupled = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=4.0,
        r_theta_c_per_w=35.0,
        device_power_w=0.5,
        ambient_temp_c=25.0,
    )

    assert coupled.converged is True
    assert coupled.thermal_runaway_risk is False
    assert coupled.exceeded_safe_temp is False
    assert 0.0 < coupled.feedback_gain < 1.0
    assert coupled.steady_temp_c > 40.0
    assert coupled.final_ir_result.sink_avg_ir_drop_v > cold.sink_avg_ir_drop_v


def test_straight_trace_grid_refinement_and_temperature_sweep() -> None:
    """Canonical straight-trace refinement (dx = w/4..w/32) and rho(T) sweep (20..120 C)."""
    length_mm = 10.0
    width_mm = 2.0
    thickness_m = oz_to_m(1.0)
    current_a = 3.0

    for divisor in (4, 8, 16, 32):
        dx_m = mm_to_m(width_mm / divisor)
        ny = divisor
        nx = int(round(length_mm / (width_mm / divisor))) + 1
        copper = np.ones((ny, nx), dtype=bool)
        src = np.zeros_like(copper)
        snk = np.zeros_like(copper)
        src[:, 0] = True
        snk[:, -1] = True

        for temp_c in (20.0, 25.0, 85.0, 120.0):
            exact = trace_ir_drop_and_power(
                mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a, temp_c=temp_c
            )
            fvm = solve_dc_ir_grid(copper, dx_m, dx_m, thickness_m, src, snk, current_a, temp_c=temp_c)

            assert math.isclose(fvm.effective_resistance_ohm, exact.resistance_ohm, rel_tol=1e-6)
            assert math.isclose(fvm.sink_avg_ir_drop_v, exact.voltage_drop_v, rel_tol=1e-6)
            assert math.isclose(fvm.joule_power_w, exact.joule_power_w, rel_tol=1e-6)
            assert math.isclose(
                fvm.peak_current_density_a_per_mm2, exact.current_density_a_per_mm2, rel_tol=1e-4
            )


def test_lcorner_90deg_squares_peaking_and_symmetry() -> None:
    """Canonical 90-degree L-corner (W=4 mm, 3W legs) refinement, |J| crowding, and symmetry."""
    width_mm = 4.0
    thickness_m = oz_to_m(1.0)
    current_a = 1.0
    temp_c = 25.0
    r_sheet = copper_resistivity(temp_c) / thickness_m

    corner_squares: list[float] = []
    for n in (4, 8, 16, 32):
        dx_m = mm_to_m(width_mm / n)
        size = 4 * n
        copper = np.zeros((size, size), dtype=bool)
        copper[:n, :] = True
        copper[:, size - n :] = True
        src = np.zeros_like(copper)
        snk = np.zeros_like(copper)
        src[:n, 0] = True
        snk[-1, size - n :] = True

        res = solve_dc_ir_grid(copper, dx_m, dx_m, thickness_m, src, snk, current_a, temp_c=temp_c)
        total_sq = res.effective_resistance_ohm / r_sheet
        leg_sq = (3.0 * n - 0.5) / n
        corner_squares.append(total_sq - 2.0 * leg_sq)

        j_inner = float(res.current_density_a_per_mm2[n - 1, size - n])
        j_outer = float(res.current_density_a_per_mm2[0, size - 1])
        assert j_inner / j_outer > 5.0
        assert math.isclose(j_inner, res.peak_current_density_a_per_mm2, rel_tol=1e-9)

        if n == 8:
            res_rot = solve_dc_ir_grid(
                np.rot90(copper, k=1),
                dx_m,
                dx_m,
                thickness_m,
                np.rot90(src, k=1),
                np.rot90(snk, k=1),
                current_a,
                temp_c=temp_c,
            )
            assert float(np.nanmax(np.abs(res_rot.voltage_v - np.rot90(res.voltage_v, k=1)))) < 1e-10

            res_mirror = solve_dc_ir_grid(
                np.fliplr(copper),
                dx_m,
                dx_m,
                thickness_m,
                np.fliplr(src),
                np.fliplr(snk),
                current_a,
                temp_c=temp_c,
            )
            assert float(np.nanmax(np.abs(res_mirror.voltage_v - np.fliplr(res.voltage_v)))) < 1e-10

    assert all(corner_squares[i] > corner_squares[i + 1] for i in range(len(corner_squares) - 1))
    assert 0.55 <= corner_squares[-1] <= 0.565


def test_coupled_electro_thermal_fixed_point_and_stability_boundary() -> None:
    """Verify exact feedback gain, closed-form T*, safe-temp cap separation, and step-1 runaway."""
    nx, ny = 51, 5
    length_m = mm_to_m(50.0)
    width_m = mm_to_m(2.0)
    thickness_m = oz_to_m(1.0)
    dx_m = length_m / (nx - 1)
    dy_m = width_m / ny
    ambient_c = 25.0

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    r_0_ohm = trace_ir_drop_and_power(length_m, width_m, thickness_m, 1.0, temp_c=20.0).resistance_ohm

    # 1. Stable verification straight trace (g = 0.35, I = 10 A -> T* = 164.7054 C)
    g_stable = 0.35
    i_stable = 10.0
    r_th_stable = g_stable / ((i_stable**2) * r_0_ohm * CU_ALPHA_20C)
    t_star_stable = (
        ambient_c + r_th_stable * (i_stable**2) * r_0_ohm * (1.0 - 20.0 * CU_ALPHA_20C)
    ) / (1.0 - g_stable)
    assert math.isclose(t_star_stable, 164.7054, abs_tol=1e-3)

    res_stable = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_stable,
        r_theta_c_per_w=r_th_stable,
        ambient_temp_c=ambient_c,
    )
    assert res_stable.converged is True
    assert res_stable.thermal_runaway_risk is False
    assert res_stable.exceeded_safe_temp is False
    assert math.isclose(res_stable.feedback_gain, g_stable, rel_tol=1e-6)
    assert math.isclose(res_stable.steady_temp_c, t_star_stable, abs_tol=0.01)

    # 2. Stable high-device-power above default 250 C cap (g = 0.000440, P_dev = 10 W, R_th = 23 C/W)
    g_high_pdev = 0.000440
    r_th_high_pdev = 23.0
    p_dev_high = 10.0
    i_high_pdev = math.sqrt(g_high_pdev / (r_th_high_pdev * r_0_ohm * CU_ALPHA_20C))
    t_star_high_pdev = (
        ambient_c
        + r_th_high_pdev * (p_dev_high + (i_high_pdev**2) * r_0_ohm * (1.0 - 20.0 * CU_ALPHA_20C))
    ) / (1.0 - g_high_pdev)
    assert math.isclose(t_star_high_pdev, 255.22, abs_tol=0.01)

    res_high_pdev = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_high_pdev,
        r_theta_c_per_w=r_th_high_pdev,
        device_power_w=p_dev_high,
        ambient_temp_c=ambient_c,
    )
    assert res_high_pdev.converged is False
    assert res_high_pdev.thermal_runaway_risk is False
    assert res_high_pdev.exceeded_safe_temp is True
    assert math.isclose(res_high_pdev.feedback_gain, g_high_pdev, rel_tol=1e-6)

    # 3. Unstable positive-feedback regime with raised cap (g = 1.02, max_safe_temp_c = 5000 C)
    g_unstable = 1.02
    i_unstable = 10.0
    r_th_unstable = g_unstable / ((i_unstable**2) * r_0_ohm * CU_ALPHA_20C)
    res_unstable = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_unstable,
        r_theta_c_per_w=r_th_unstable,
        ambient_temp_c=ambient_c,
        max_safe_temp_c=5000.0,
        max_iter=15,
    )
    assert res_unstable.iterations == 1
    assert res_unstable.converged is False
    assert res_unstable.thermal_runaway_risk is True
    assert math.isclose(res_unstable.feedback_gain, g_unstable, rel_tol=1e-6)

    # 4. Exact unity-gain boundary (g = 1.0) triggers step-1 runaway
    r_th_unity = 1.0 / ((i_unstable**2) * r_0_ohm * CU_ALPHA_20C)
    res_unity = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=i_unstable,
        r_theta_c_per_w=r_th_unity,
        ambient_temp_c=ambient_c,
        max_safe_temp_c=5000.0,
    )
    assert res_unity.iterations == 1
    assert res_unity.converged is False
    assert res_unity.thermal_runaway_risk is True
    assert math.isclose(res_unity.feedback_gain, 1.0, rel_tol=1e-6)

    # 5. Non-finite ambient temperatures are rejected before matrix assembly
    for bad_temp in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="ambient_temp_c"):
            solve_coupled_electro_thermal(
                copper,
                dx_m,
                dy_m,
                thickness_m,
                src,
                snk,
                current_a=1.0,
                r_theta_c_per_w=10.0,
                ambient_temp_c=bad_temp,
            )


def test_solve_dc_ir_grid_rejects_nonfinite_and_nonpositive_resistivity_temperatures() -> None:
    copper = np.ones((3, 5), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    for bad_temp in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="temp_c"):
            solve_dc_ir_grid(
                copper,
                dx_m=1.0e-3,
                dy_m=1.0e-3,
                thickness_m=oz_to_m(1.0),
                source_mask=src,
                sink_mask=snk,
                current_a=1.0,
                temp_c=bad_temp,
            )

    with pytest.raises(ValueError, match="copper_resistivity"):
        solve_dc_ir_grid(
            copper,
            dx_m=1.0e-3,
            dy_m=1.0e-3,
            thickness_m=oz_to_m(1.0),
            source_mask=src,
            sink_mask=snk,
            current_a=1.0,
            temp_c=-300.0,
        )


def test_analytical_helpers_sanity() -> None:
    assert copper_resistivity(85.0) > copper_resistivity(25.0)
    r_via = via_barrel_resistance_ohm(
        drill_diam_m=mm_to_m(0.3),
        plating_thickness_m=20.0e-6,
        barrel_length_m=mm_to_m(1.6),
    )
    assert 0.5e-3 < r_via < 5.0e-3
    assert ipc2152_approx_current_a(cross_section_mil2=40.0, delta_t_c=10.0) > 1.5

    with pytest.raises(ValueError):
        via_barrel_resistance_ohm(0.0, 20e-6, 1.6e-3)


# ===========================================================================
# Source: test_units_and_ir.py
# ===========================================================================


def test_unit_conversions() -> None:
    assert math.isclose(mm_to_m(25.4), 0.0254, rel_tol=1e-12)
    assert math.isclose(mil_to_mm(100.0), 2.54, rel_tol=1e-12)
    assert math.isclose(epcb2_units_to_mm(1.0), 0.0254, rel_tol=1e-12)
    assert math.isclose(epcb2_units_to_mm(100.0), 2.54, rel_tol=1e-12)
    assert math.isclose(epcb2_poured_units_to_mm(10.0), 2.54, rel_tol=1e-12)
    assert math.isclose(oz_to_m(1.0), 34.798e-6, rel_tol=1e-12)
    assert math.isclose(oz_to_m(2.0), 69.596e-6, rel_tol=1e-12)

    with pytest.raises(ValueError):
        oz_to_m(0.0)


def test_board_geometry_queries() -> None:
    board = BoardGeometry(
        name="demo_4layer",
        stackup=[
            StackupLayer(name="Top", index=1, kind="copper", thickness_m=oz_to_m(1.0)),
            StackupLayer(
                name="Core1", index=2, kind="dielectric", thickness_m=0.2e-3, material="FR4"
            ),
            StackupLayer(name="Inner1_GND", index=3, kind="copper", thickness_m=oz_to_m(0.5)),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="VCC_3V3", layer="Top", start_mm=(0.0, 0.0), end_mm=(20.0, 0.0), width_mm=1.0
            ),
            TraceSegment(
                net="USB_DP", layer="Top", start_mm=(0.0, 5.0), end_mm=(20.0, 5.0), width_mm=0.2
            ),
        ],
    )

    assert [layer.name for layer in board.copper_layers()] == ["Top", "Inner1_GND"]
    assert len(board.traces_on_net("VCC_3V3")) == 1
    assert len(board.polygons_on_layer("Inner1_GND", net="GND")) == 1
    assert len(board.polygons_on_layer("Inner1_GND", net="VCC_3V3")) == 0


def test_board_geometry_extended_helpers() -> None:
    board = BoardGeometry(
        name="extended_board",
        stackup=[
            StackupLayer(
                name="Bottom", index=3, kind="copper", thickness_m=oz_to_m(1.0), layer_id=2
            ),
            StackupLayer(name="Top", index=1, kind="copper", thickness_m=oz_to_m(1.0), layer_id=1),
            StackupLayer(
                name="Core", index=2, kind="dielectric", thickness_m=1.2e-3, material="FR4"
            ),
        ],
        pads=[
            Pad("U1", "1", "VCC_3V3", "Top", 10.0, 5.0, 0.8, 0.8),
            Pad("C1", "1", "VCC_3V3", "Top", 12.0, 5.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "Top", 13.0, 5.0, 0.6, 0.6),
            Pad("U1", "2", "GND", "Top", 10.0, 6.0, 0.8, 0.8),
        ],
        vias=[Via("GND", 13.0, 5.5, 0.2, 0.35, "Top", "Bottom")],
        components=[Component("U1", "e1", "Top", 10.0, 5.5, footprint="fp1")],
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 25.0), (0.0, 25.0))),
        pours=[PourRegion("p1", "GND", "Bottom", ((0.0, 0.0), (40.0, 0.0), (40.0, 25.0)))],
        layer_id_to_name={1: "Top", 2: "Bottom"},
    )

    assert [layer.name for layer in board.ordered_stackup()] == ["Top", "Core", "Bottom"]
    assert [layer.name for layer in board.copper_layers()] == ["Top", "Bottom"]
    assert board.net_to_refs() == {"GND": ["C1", "U1"], "VCC_3V3": ["C1", "U1"]}
    assert board.bounding_box_mm() == (0.0, 0.0, 40.0, 25.0)
    assert board.resolve_layer_name(2) == "Bottom"
    assert board.layer_name_to_id()["Top"] == 1
    assert len(board.vias_on_net("GND")) == 1
    assert len(board.pads_on_net("VCC_3V3")) == 2


# ===========================================================================
# Source: test_solver_v02.py
# ===========================================================================

T_1OZ = oz_to_m(1.0)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _two_layer_stackup() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 0, "copper", T_1OZ),
        StackupLayer("Core", 1, "dielectric", 1.5e-3),
        StackupLayer("BottomLayer", 2, "copper", T_1OZ),
    ]


def _loop_board(*, with_gnd: bool = True) -> BoardGeometry:
    """5V and 3V3 traces on Top, identical mirrored GND return traces on Bottom."""
    traces = [
        TraceSegment("5V", "TopLayer", (2.0, 5.0), (28.0, 5.0), 1.0),
        TraceSegment("3V3", "TopLayer", (2.0, 10.0), (28.0, 10.0), 0.5),
    ]
    pads = [
        Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
        Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        Pad("J1", "3", "3V3", "TopLayer", 2.0, 10.0, 1.0, 1.0),
        Pad("U2", "1", "3V3", "TopLayer", 28.0, 10.0, 1.0, 1.0),
    ]
    if with_gnd:
        traces.append(TraceSegment("GND", "BottomLayer", (2.0, 5.0), (28.0, 5.0), 1.0))
        pads += [
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "2", "GND", "BottomLayer", 28.0, 5.0, 1.5, 1.5),
        ]
    return BoardGeometry(
        name="loop",
        stackup=_two_layer_stackup(),
        traces=traces,
        pads=pads,
        components=[
            Component("U1", "c1", "TopLayer", 28.0, 5.0),
            Component("U9", "c9", "BottomLayer", 15.0, 2.0),
        ],
    )


def test_dc_ir_25d_uses_shared_copper_alpha_constant() -> None:
    from eprjphys.solvers import dc_ir_core as dc_ir_core_module

    src = inspect.getsource(dc_ir_25d_module) + "\n" + inspect.getsource(dc_ir_core_module)
    assert "0.00393" not in src
    assert "CU_ALPHA_20C" in src

    board = BoardGeometry(
        name="alpha",
        stackup=[StackupLayer("TopLayer", 0, "copper", T_1OZ)],
        traces=[TraceSegment("N", "TopLayer", (0.0, 0.5), (20.0, 0.5), 1.0)],
        pads=[
            Pad("J1", "1", "N", "TopLayer", 0.25, 0.5, 0.5, 1.0),
            Pad("U1", "1", "N", "TopLayer", 19.75, 0.5, 0.5, 1.0),
        ],
    )
    kw = {"source_refs": ["J1"], "sink_refs": ["U1"], "total_current_a": 1.0, "dx_mm": 0.25}
    cold = solve_dc_ir_from_board(board, "N", temp_c=20.0, **kw)
    hot = solve_dc_ir_from_board(board, "N", temp_c=120.0, **kw)
    ratio = hot.effective_resistance_ohm / cold.effective_resistance_ohm
    assert ratio == pytest.approx(1.0 + CU_ALPHA_20C * 100.0, rel=1e-9)


def _via_result(resistance_ohm: float, current_a: float = 1.5) -> ViaCurrentResult:
    return ViaCurrentResult(
        via_id="V1",
        net="5V",
        x_mm=1.0,
        y_mm=2.0,
        start_layer="TopLayer",
        end_layer="BottomLayer",
        drill_mm=0.3,
        pad_mm=0.6,
        plating_m=20.0e-6,
        barrel_length_m=1.6e-3,
        resistance_ohm=resistance_ohm,
        current_a=current_a,
        joule_power_w=0.0,
    )


def test_via_load_spec_from_via_current_keeps_solved_resistance() -> None:
    spec = ViaLoadSpec.from_via_current(_via_result(2.5e-3))
    assert spec.resistance_ohm == pytest.approx(2.5e-3)
    assert spec.via_id == "V1" and spec.net == "5V" and spec.pad_mm == pytest.approx(0.6)
    assert spec.barrel_length_m == pytest.approx(1.6e-3)
    # Non-positive / non-finite resistances fall back to geometric recomputation.
    assert ViaLoadSpec.from_via_current(_via_result(0.0)).resistance_ohm is None
    assert ViaLoadSpec.from_via_current(_via_result(float("nan"))).resistance_ohm is None


def test_check_via_currents_prefers_explicit_resistance() -> None:
    ambient = 25.0
    geometric = ViaLoadSpec(via_id="G", current_a=1.0, drill_mm=0.3)
    explicit = ViaLoadSpec(via_id="E", current_a=1.0, drill_mm=0.3, resistance_ohm=0.5e-3)
    rep = check_via_currents([geometric, explicit], ambient_temp_c=ambient)
    by_id = {a.via_id: a for a in rep.assessments}

    g = by_id["G"]
    op_t = ambient + g.estimated_temp_rise_c
    expect_geo = via_barrel_resistance_ohm(0.3e-3, 20.0e-6, 1.6e-3, temp_c=op_t)
    assert g.resistance_ohm == pytest.approx(expect_geo, rel=1e-12)

    e = by_id["E"]
    scale = copper_resistivity(ambient + e.estimated_temp_rise_c) / copper_resistivity(ambient)
    assert e.resistance_ohm == pytest.approx(0.5e-3 * scale, rel=1e-12)
    assert e.joule_power_w == pytest.approx(1.0 * 0.5e-3 * scale, rel=1e-12)
    assert e.resistance_ohm < g.resistance_ohm

    # ViaCurrentResult input routes through the solved resistance as well.
    rep_res = check_via_currents([_via_result(0.5e-3, current_a=1.0)], ambient_temp_c=ambient)
    assert rep_res.assessments[0].resistance_ohm == pytest.approx(e.resistance_ohm, rel=1e-12)


def _square_board_thermal(mats: ThermalMaterialProps) -> np.ndarray:
    nx = ny = 30
    xs = (np.arange(nx) + 0.5) * 1.0
    ys = (np.arange(ny) + 0.5) * 1.0
    layers = [
        ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=0.3, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", T_1OZ, copper_fill=0.8, z_mm=1.6),
    ]
    res = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        heat_sources=[HeatSourceSpec("U1", "TopLayer", (15.0, 15.0, 4.0, 4.0), 1.5)],
        materials=mats,
    )
    return res.temperature_c


def _ipc_trace_current_for_rise(width_mm: float, target_rise_c: float) -> float:
    """Current (A) that heats an isolated 1 oz external trace to `target_rise_c` peak rise.

    Long-trace (2D cross-section) model: a 1 mm slice along the trace with insulated ends,
    80 mm of bare test board on either side, 0.25 mm cells.
    """
    dx = 0.25
    nx, ny = 4, 320
    xs = (np.arange(nx) + 0.5) * dx
    ys = (np.arange(ny) + 0.5) * dx
    n_w = max(1, int(math.ceil(width_mm / dx - 1e-9)))
    r0 = ny // 2 - n_w // 2
    fill = np.zeros((ny, nx))
    fill[r0 : r0 + n_w, :] = width_mm / (n_w * dx)
    layer = [ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=fill, z_mm=0.0)]

    def peak_rise(q_w_per_m: float) -> float:
        q = np.zeros((1, ny, nx))
        q[0, r0 : r0 + n_w, :] = q_w_per_m * dx * 1e-3 / n_w
        res = solve_thermal_25d(
            layer,
            xs,
            ys,
            dx,
            dx,
            joule_power_map_w=q,
            materials=IPC2152_TEST_BOARD_PROPS,
            default_board_thickness_mm=IPC2152_TEST_BOARD_THICKNESS_MM,
            rad_max_iter=60,
            rad_tol_c=1e-4,
            solver="spsolve",
        )
        return float(np.max(res.temp_rise_c))

    q = 1.0
    for _ in range(25):
        rise = peak_rise(q)
        if abs(rise / target_rise_c - 1.0) < 1e-4:
            break
        q *= target_rise_c / rise
    rho_hot = copper_resistivity(25.0 + target_rise_c)
    return math.sqrt(q * width_mm * 1e-3 * T_1OZ / rho_hot)


IPC_WIDTHS_MM = (0.5, 1.0, 2.0, 4.0)


IPC_RISES_C = (10.0, 20.0, 30.0)


def _single_layer_board(traces: list[TraceSegment], polygons=()) -> BoardGeometry:
    return BoardGeometry(
        name="roi",
        stackup=[StackupLayer("TopLayer", 0, "copper", T_1OZ)],
        traces=traces,
        polygons=list(polygons),
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        ],
    )


def _coarse(board: BoardGeometry, dx_mm: float = 0.5):
    return solve_dc_ir_from_board(
        board,
        "5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        v_source=5.0,
        total_current_a=3.0,
        dx_mm=dx_mm,
    )


def test_roi_refinement_straight_trace_conserves_current() -> None:
    board = _single_layer_board([TraceSegment("5V", "TopLayer", (2.0, 5.0), (28.0, 5.0), 1.0)])
    coarse = _coarse(board)
    roi = refine_dc_ir_hotspot_roi(
        board, "5V", coarse, center_mm=(15.0, 5.0), window_half_mm=3.0, fine_dx_mm=0.1
    )
    assert isinstance(roi, RoiRefinementResult)
    assert roi.center_mm == (15.0, 5.0)
    assert roi.coarse_dx_mm == pytest.approx(0.5) and roi.fine_dx_mm == pytest.approx(0.1)
    wx0, wy0, wx1, wy1 = roi.window_bounds_mm
    assert (wx0, wx1) == pytest.approx((12.0, 18.0))
    # Y window is clamped to the coarse grid extent (trace-only board is ~1.5 mm tall).
    assert wy0 >= float(coarse.y_coords_mm[0] - 0.5 * coarse.dy_mm) - 1e-9
    assert wy1 <= float(coarse.y_coords_mm[-1] + 0.5 * coarse.dy_mm) + 1e-9

    # Two ports (left/right cuts) carrying the conserved 3 A through the window.
    assert roi.port_count == 2 and roi.flux_corrected
    assert roi.boundary_terminal_count > 2
    assert sorted(roi.coarse_port_currents_a) == pytest.approx([-3.0, 3.0], rel=1e-6)
    np.testing.assert_allclose(roi.fine_port_currents_a, roi.coarse_port_currents_a, rtol=1e-6)

    # Fine |J| is uniform and equals I / (rasterized fine width * t).
    fine = roi.fine_result
    col = len(fine.x_coords_mm) // 2
    n_rows = int(np.count_nonzero(fine.active_mask[0, :, col]))
    expect_j = 3.0 / (n_rows * roi.fine_dx_mm * T_1OZ * 1e3)
    assert roi.fine_peak_j_a_per_mm2 == pytest.approx(expect_j, rel=1e-6)
    # The coarse raster of the 1 mm trace is 1.5 mm tall, but width-true conductance scaling
    # keeps its current density at the analytical value; the fine grid stays within ~10 %.
    exact_j = 3.0 / (1.0 * T_1OZ * 1e3)
    assert roi.coarse_peak_j_a_per_mm2 == pytest.approx(exact_j, rel=0.05)
    assert roi.fine_peak_j_a_per_mm2 == pytest.approx(exact_j, rel=0.10)
    # Drops stay referenced to the 5 V coarse source and are of the same magnitude.
    assert roi.coarse_max_drop_v > 0.0
    assert roi.fine_max_drop_v == pytest.approx(roi.coarse_max_drop_v, rel=0.25)


def test_roi_refinement_resolves_neckdown_hotspot_by_default_center() -> None:
    # 2 mm wide trace with a 0.3 mm x 2 mm neck in the middle.
    traces = [
        TraceSegment("5V", "TopLayer", (2.0, 5.0), (14.0, 5.0), 2.0),
        TraceSegment("5V", "TopLayer", (14.0, 5.0), (16.0, 5.0), 0.3),
        TraceSegment("5V", "TopLayer", (16.0, 5.0), (28.0, 5.0), 2.0),
    ]
    board = _single_layer_board(traces)
    coarse = _coarse(board)
    assert coarse.hotspots, "coarse solve must report hotspots"
    roi = refine_dc_ir_hotspot_roi(board, "5V", coarse, window_half_mm=2.5, fine_dx_mm=0.05)
    # Default centre is the top coarse hotspot, which lies on the neck.
    assert roi.center_mm == (coarse.hotspots[0].x_mm, coarse.hotspots[0].y_mm)
    assert 13.0 <= roi.center_mm[0] <= 17.0
    assert roi.flux_corrected
    np.testing.assert_allclose(roi.fine_port_currents_a, roi.coarse_port_currents_a, rtol=1e-6)
    # Width-corrected coarse conductance already resolves the sub-cell neck.
    # Check both meshes against I / (w * t), not an artificial rise on refinement.
    neck_exact = 3.0 / (0.3 * T_1OZ * 1e3)
    assert roi.coarse_peak_j_a_per_mm2 == pytest.approx(neck_exact, rel=0.05)
    assert roi.fine_peak_j_a_per_mm2 == pytest.approx(neck_exact, rel=0.10)
    assert roi.fine_peak_j_a_per_mm2 == pytest.approx(roi.coarse_peak_j_a_per_mm2, rel=0.10)
    assert roi.fine_result.hotspots[0].current_density_a_per_mm2 == pytest.approx(
        roi.fine_peak_j_a_per_mm2
    )


def test_roi_refinement_with_interior_source_pad_and_via() -> None:
    board = BoardGeometry(
        name="roi2",
        stackup=_two_layer_stackup(),
        traces=[
            TraceSegment("5V", "TopLayer", (2.0, 5.0), (15.0, 5.0), 1.0),
            TraceSegment("5V", "BottomLayer", (15.0, 5.0), (28.0, 5.0), 1.0),
        ],
        vias=[Via("5V", 15.0, 5.0, 0.3, 0.8, "TopLayer", "BottomLayer")],
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "1", "5V", "BottomLayer", 28.0, 5.0, 1.5, 1.5),
        ],
    )
    coarse = _coarse(board)

    # Window around the via: pass-through ROI with ports on two layers.
    via_roi = refine_dc_ir_hotspot_roi(
        board, "5V", coarse, center_mm=(15.0, 5.0), window_half_mm=3.0, fine_dx_mm=0.1
    )
    assert via_roi.port_count == 2 and via_roi.flux_corrected
    np.testing.assert_allclose(
        via_roi.fine_port_currents_a, via_roi.coarse_port_currents_a, rtol=1e-6
    )
    assert len(via_roi.fine_result.via_currents) == 1
    assert via_roi.fine_result.via_currents[0].abs_current_a == pytest.approx(3.0, rel=1e-6)

    # Window containing the source pad: the pad is re-imposed at 5 V, one cut port remains.
    src_roi = refine_dc_ir_hotspot_roi(
        board,
        "5V",
        coarse,
        center_mm=(4.0, 5.0),
        window_half_mm=3.0,
        fine_dx_mm=0.1,
        source_refs=["J1"],
    )
    assert src_roi.port_count == 1 and src_roi.flux_corrected
    assert src_roi.coarse_port_currents_a[0] == pytest.approx(-3.0, rel=1e-6)
    assert src_roi.fine_port_currents_a[0] == pytest.approx(-3.0, rel=1e-6)
    assert src_roi.fine_result.reference_voltage_v == pytest.approx(5.0)
    assert src_roi.fine_result.source_current_a == pytest.approx(0.0, abs=1e-6)

    # Without flux matching the raw interpolated boundary is used as-is.
    raw = refine_dc_ir_hotspot_roi(
        board,
        "5V",
        coarse,
        center_mm=(15.0, 5.0),
        window_half_mm=3.0,
        fine_dx_mm=0.1,
        match_coarse_port_currents=False,
    )
    assert raw.flux_corrected is False
    assert raw.boundary_terminal_count == via_roi.boundary_terminal_count


def test_roi_refinement_validation() -> None:
    board = _single_layer_board([TraceSegment("5V", "TopLayer", (2.0, 5.0), (28.0, 5.0), 1.0)])
    coarse = _coarse(board)
    with pytest.raises(ValueError, match="window_half_mm"):
        refine_dc_ir_hotspot_roi(board, "5V", coarse, center_mm=(15.0, 5.0), window_half_mm=0.0)
    with pytest.raises(ValueError, match="fine_dx_mm"):
        refine_dc_ir_hotspot_roi(board, "5V", coarse, center_mm=(15.0, 5.0), fine_dx_mm=0.0)
    with pytest.raises(ValueError, match="does not overlap"):
        refine_dc_ir_hotspot_roi(board, "5V", coarse, center_mm=(200.0, 200.0))
    no_hot = _coarse(board)
    no_hot.hotspots = []
    with pytest.raises(ValueError, match="hotspots"):
        refine_dc_ir_hotspot_roi(board, "5V", no_hot)
    with pytest.raises(ValueError, match="total_current_a"):
        refine_dc_ir_hotspot_roi(
            board, "5V", coarse, center_mm=(27.0, 5.0), window_half_mm=2.0, sink_refs=["U1"]
        )


# ===========================================================================
# Source: test_solver_25d.py
# ===========================================================================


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
        res_notched.peak_current_density_a_per_mm2 > res_clean.peak_current_density_a_per_mm2 * 1.4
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


# ===========================================================================
# Source: test_cut_cell_dc_ir.py
# ===========================================================================

T_CU = 35e-6


OFFSET = (0.0371, 0.0219)


def _relief_pour(*, moat: float = 0.12, pad: float = 1.0, spoke: float = 0.25, half: float = 4.0):
    """Square pour, centred pad, ring moat and four spokes (shifted off the lattice)."""
    pour = box(-half, -half, half, half)
    hole = box(-pad / 2 - moat, -pad / 2 - moat, pad / 2 + moat, pad / 2 + moat)
    spokes = [
        box(-spoke / 2, -pad / 2 - 2 * moat, spoke / 2, pad / 2 + 2 * moat),
        box(-pad / 2 - 2 * moat, -spoke / 2, pad / 2 + 2 * moat, spoke / 2),
    ]
    copper = unary_union([pour.difference(hole), box(-pad / 2, -pad / 2, pad / 2, pad / 2)])
    if spoke > 0.0:
        copper = unary_union([copper, *spokes]).intersection(pour)
    return translate(copper, *OFFSET)


def _relief_resistance(dx: float, *, use_cut_cells: bool = True, spoke: float = 0.25):
    geom = _relief_pour(spoke=spoke)
    src = translate(box(-4.0, -4.0, 4.0, 4.0).difference(box(-3.5, -3.5, 3.5, 3.5)), *OFFSET)
    snk = translate(box(-0.5, -0.5, 0.5, 0.5), *OFFSET)
    res = solve_dc_ir_25d(
        [LayerCopperSpec("Top", T_CU, polygons=[geom])],
        [TerminalSpec("SRC", "Top", src, voltage_v=1.0)],
        [TerminalSpec("PAD", "Top", snk, current_a=1.0)],
        dx_mm=dx,
        dy_mm=dx,
        use_cut_cells=use_cut_cells,
    )
    return (1.0 - res.sink_voltages_v["PAD"]) / 1.0, res


def test_split_cells_keep_pad_and_pour_apart():
    # Without spokes the pad is an island even though it shares cells with the pour
    # across the 0.12 mm moat (pad=0.7 mm puts the moat squarely inside 0.5 mm cells).
    src = translate(box(-4.0, -4.0, -3.5, 4.0), *OFFSET)
    pad = translate(box(-0.35, -0.35, 0.35, 0.35), *OFFSET)
    layers = [LayerCopperSpec("Top", T_CU, polygons=[_relief_pour(pad=0.7, spoke=0.0)])]
    with pytest.raises(ValueError, match="disconnected"):
        solve_dc_ir_25d(
            layers,
            [TerminalSpec("SRC", "Top", src, voltage_v=1.0)],
            [TerminalSpec("PAD", "Top", pad, current_a=1.0)],
            dx_mm=0.5,
            dy_mm=0.5,
        )
    mesh = CopperMesh.from_specs(layers, dx_mm=0.5, dy_mm=0.5, use_cut_cells=True)
    assert mesh.split_cells
    assert mesh.n_comp == 2
    for pieces in mesh.split_cells.values():
        assert len({int(mesh.labels[node]) for node, _, _ in pieces}) == 2
    pad_nodes, weights = mesh.resolve_terminal_nodes(0, pad)
    assert len({int(mesh.labels[n]) for n in pad_nodes}) == 1
    assert math.isclose(float(weights.sum()), 1.0)


def _strip_slope(angle_deg: float, dx: float = 0.5, width: float = 0.25, length: float = 40.0):
    """Sheet squares per mm from the potential gradient along a rotated narrow strip."""
    pad = 4.0
    copper = unary_union(
        [
            box(0.0, -width / 2, length, width / 2),
            box(-pad, -pad / 2, 0.0, pad / 2),
            box(length, -pad / 2, length + pad, pad / 2),
        ]
    )
    src = box(-pad / 2 - 1.0, -1.0, -pad / 2 + 1.0, 1.0)
    snk = box(length + pad / 2 - 1.0, -1.0, length + pad / 2 + 1.0, 1.0)

    def place(g):
        return translate(rotate(g, angle_deg, origin=(0.0, 0.0)), *OFFSET)

    model = CachedDCIRModel.from_specs(
        [LayerCopperSpec("Top", T_CU, polygons=[place(copper)])],
        [TerminalSpec("SRC", "Top", place(src), voltage_v=1.0)],
        [TerminalSpec("SNK", "Top", place(snk), current_a=1.0)],
        dx_mm=dx,
        dy_mm=dx,
    )
    res = model.solve_with_temperature(25.0)
    assert res.balance is not None and res.balance.passed
    theta = math.radians(angle_deg)
    axis = np.array([math.cos(theta), math.sin(theta)])
    s, v, w = [], [], []
    for (_, _, _), pieces in model.mesh.cut_cells.items():
        for node, poly, area in pieces:
            pos = np.asarray(poly.centroid.coords[0]) - OFFSET
            along = float(pos @ axis)
            if 5.0 < along < length - 5.0 and abs(float(pos @ [-axis[1], axis[0]])) < width:
                s.append(along)
                v.append(res.node_voltage_v[node])
                w.append(area)
    slope = np.polyfit(np.asarray(s), np.asarray(v), 1, w=np.sqrt(w))[0]
    r_sheet = copper_resistivity(25.0) / T_CU
    return -slope / r_sheet


def test_rotated_narrow_strip_matches_sheet_squares():
    width = 0.25
    squares = {ang: _strip_slope(ang, width=width) for ang in (0, 15, 30, 45, 60)}
    expected = 1.0 / width
    for ang, value in squares.items():
        assert abs(value / expected - 1.0) < 0.02, (ang, value, expected)
    values = np.array(list(squares.values()))
    assert (values.max() - values.min()) / values.mean() < 0.02, squares


def _relief_board() -> BoardGeometry:
    """+3V3 pour with a thermal relief around the load pad, GND pour on the bottom."""
    board = BoardGeometry(
        "relief_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", T_CU),
            StackupLayer("Core", 1, "dielectric", 0.2e-3, permittivity=4.4),
            StackupLayer("Bottom", 2, "copper", T_CU),
        ],
        components=[
            Component("U1", "LDO_3V3", "SOT-23", "Top", 1.0, 0.0),
            Component("C1", "10uF", "C0805", "Top", 6.0, 0.0),
            Component("U2", "MCU", "QFN-32", "Top", 10.0, 0.0),
        ],
    )
    moat, pad = 0.12, 0.8

    def relief(cx: float, cy: float, base):
        hole = box(
            cx - pad / 2 - moat, cy - pad / 2 - moat, cx + pad / 2 + moat, cy + pad / 2 + moat
        )
        spokes = unary_union(
            [
                box(cx - 0.125, cy - pad, cx + 0.125, cy + pad),
                box(cx - pad, cy - 0.125, cx + pad, cy + 0.125),
            ]
        )
        return unary_union(
            [
                base.difference(hole),
                spokes,
                box(cx - pad / 2, cy - pad / 2, cx + pad / 2, cy + pad / 2),
            ]
        )

    top = relief(9.8, 0.13, box(0.0, -2.0, 12.0, 2.0))
    bottom = relief(9.8, 0.13, box(0.0, -2.0, 12.0, 2.0))
    for net, layer, geom in (("+3V3", "Top", top), ("GND", "Bottom", bottom)):
        board.polygons.append(
            CopperPolygon(
                net=net,
                layer=layer,
                exterior_mm=tuple(geom.exterior.coords),
                holes_mm=tuple(tuple(r.coords) for r in geom.interiors),
            )
        )
    for ref, x, y, size in (("U1", 1.0, 0.13, 0.8), ("C1", 6.0, 0.13, 0.6), ("U2", 9.8, 0.13, 0.8)):
        board.pads.append(Pad(ref, "1", "+3V3", "Top", x, y, size, size))
        board.pads.append(Pad(ref, "2", "GND", "Bottom", x, y, size, size))
    return board


@pytest.mark.parametrize("net,side", [("+3V3", "supply"), ("GND", "return")])
def test_impedance_preserves_sub_cell_break_in_copper(net, side):
    board = _relief_board()
    # A real 80 µm gap across the sheet must remain open on a 500 µm lattice.
    sheet = next(p for p in board.polygons if p.net == net)
    board.polygons.remove(sheet)
    for left, right in ((0.0, 3.08), (3.16, 12.0)):
        board.polygons.append(
            CopperPolygon(net, sheet.layer, tuple(box(left, -2, right, 2).exterior.coords))
        )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=0.1,
                source_refs=["U1"],
                load_refs=["U2"],
            )
        ],
    )
    result = run_integrity(board, "zprofile", intent=intent, config={"dx_mm": 0.5})
    assert result["status"] == "DISCONNECTED"
    assert not result["profiles"]
    assert result["dc"]["loads"][0]["path"] == side
