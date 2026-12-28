"""v0.2 solvers: multi-rail PDN loops, ROI refinement, via resistance, IPC-2152 convection."""

from __future__ import annotations

import inspect
import math

import numpy as np
import pytest

from eprjphys.core.intent import DevicePowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import CU_ALPHA_20C, MIL_TO_METERS, oz_to_m
from eprjphys.solvers import (
    IPC2152_TEST_BOARD_PROPS,
    IPC2152_TEST_BOARD_THICKNESS_MM,
    HeatSourceSpec,
    MultiRailPdnResult,
    RailSolveSpec,
    RoiRefinementResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ViaCurrentResult,
    ViaLoadSpec,
    check_via_currents,
    copper_resistivity,
    device_intents_to_heat_sources,
    ipc2152_approx_current_a,
    ipc2152_natural_convection_h,
    refine_dc_ir_hotspot_roi,
    solve_dc_ir_from_board,
    solve_multirail_pdn,
    solve_thermal_25d,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers import dc_ir_25d as dc_ir_25d_module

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


# ---------------------------------------------------------------------------------------------
# Solver polish: alpha constant and via resistance passthrough
# ---------------------------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------------------------
# IPC-2152 temperature-dependent natural convection
# ---------------------------------------------------------------------------------------------


def test_natural_convection_h_physical_behaviour() -> None:
    rises = np.array([0.0, 5.0, 10.0, 20.0, 40.0, 80.0])
    h_up = ipc2152_natural_convection_h(rises, 0.025, "horizontal_up")
    h_down = ipc2152_natural_convection_h(rises, 0.025, "horizontal_down")
    h_vert = ipc2152_natural_convection_h(rises, 0.025, "vertical")
    for h in (h_up, h_down, h_vert):
        assert np.all(np.isfinite(h)) and np.all(h > 0.0)
        assert np.all(np.diff(h) > 0.0)  # stronger buoyancy with larger dT
    # Hot-side-up plates convect better than hot-side-down plates.
    assert np.all(h_up > h_down)
    # Textbook magnitude: 50x50 mm board (L = A/P = 12.5 mm) at dT = 20 C, hot side up.
    h_board = float(ipc2152_natural_convection_h(20.0, 0.0125, "horizontal_up"))
    assert 7.0 < h_board < 12.0
    # Laminar scaling: h ~ dT^(1/4) for the hot-up correlation.
    h10 = float(ipc2152_natural_convection_h(10.0, 0.05, "horizontal_up"))
    h40 = float(ipc2152_natural_convection_h(40.0, 0.05, "horizontal_up"))
    assert h40 / h10 == pytest.approx(4.0**0.25, rel=0.06)
    # Negative rises are treated by magnitude; scalar input returns a 0-d array.
    assert float(ipc2152_natural_convection_h(-10.0, 0.05)) == pytest.approx(h10)

    with pytest.raises(ValueError, match="char_length_m"):
        ipc2152_natural_convection_h(10.0, 0.0)
    with pytest.raises(ValueError, match="orientation"):
        ipc2152_natural_convection_h(10.0, 0.01, "sideways")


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


def test_temp_dependent_convection_is_opt_in() -> None:
    assert ThermalMaterialProps().use_temp_dependent_convection is False
    baseline = _square_board_thermal(ThermalMaterialProps())
    explicit_off = _square_board_thermal(ThermalMaterialProps(use_temp_dependent_convection=False))
    np.testing.assert_array_equal(baseline, explicit_off)

    on = _square_board_thermal(ThermalMaterialProps(use_temp_dependent_convection=True))
    assert np.all(np.isfinite(on))
    assert not np.allclose(on, baseline)
    vertical = _square_board_thermal(
        ThermalMaterialProps(
            use_temp_dependent_convection=True,
            convection_orientation="vertical",
            convection_char_length_m=0.03,
        )
    )
    assert np.max(vertical) != pytest.approx(np.max(on), rel=1e-6)

    with pytest.raises(ValueError, match="convection_orientation"):
        _square_board_thermal(
            ThermalMaterialProps(use_temp_dependent_convection=True, convection_orientation="up")
        )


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


@pytest.mark.parametrize("width_mm", IPC_WIDTHS_MM)
def test_ipc2152_external_1oz_calibration_within_15_percent(width_mm: float) -> None:
    area_mil2 = (width_mm * 1e-3 * T_1OZ) / (MIL_TO_METERS * MIL_TO_METERS)
    for rise in IPC_RISES_C:
        ref = ipc2152_approx_current_a(area_mil2, rise, internal=False)
        model = _ipc_trace_current_for_rise(width_mm, rise)
        err = model / ref - 1.0
        assert abs(err) <= 0.15, f"w={width_mm} mm dT={rise} C: {model:.3f} A vs {ref:.3f} A"


def test_ipc2152_preset_is_temp_dependent() -> None:
    assert IPC2152_TEST_BOARD_PROPS.use_temp_dependent_convection is True
    assert IPC2152_TEST_BOARD_PROPS.convection_orientation == "vertical"
    assert math.isclose(IPC2152_TEST_BOARD_THICKNESS_MM, 1.78)


# ---------------------------------------------------------------------------------------------
# Device intents -> heat sources
# ---------------------------------------------------------------------------------------------


def test_device_intents_to_heat_sources_mapping() -> None:
    board = _loop_board()
    board.pads.append(Pad("U1", "3", "NC", "TopLayer", 26.0, 7.0, 0.5, 0.5))
    devices = [
        DevicePowerIntent("U1", dissipation_w=1.2),
        DevicePowerIntent("U9", dissipation_w=0.4),  # component only, no pads
        DevicePowerIntent("U2", dissipation_w=0.0),  # zero dissipation -> skipped
        DevicePowerIntent("J1", dissipation_w=None),  # unspecified -> skipped
        DevicePowerIntent("U404", dissipation_w=0.3),  # not on board -> skipped
    ]
    sources = device_intents_to_heat_sources(board, devices)
    assert [s.name for s in sources] == ["U1", "U9"]

    u1 = sources[0]
    # Pad bounding box: U1.1 (28,5, 1.5x1.5) + U1.2 on Bottom + U1.3 (26,7, 0.5x0.5).
    cx, cy, w, h = u1.region
    assert (cx - 0.5 * w, cx + 0.5 * w) == pytest.approx((25.75, 28.75))
    assert (cy - 0.5 * h, cy + 0.5 * h) == pytest.approx((4.25, 7.25))
    assert u1.layer == "TopLayer"  # two of three pads on Top
    assert u1.power_w == pytest.approx(1.2)

    u9 = sources[1]
    assert u9.region == pytest.approx((15.0, 2.0, 2.0, 2.0))
    assert u9.layer == "BottomLayer"

    with pytest.raises(ValueError, match="U404"):
        device_intents_to_heat_sources(board, devices, strict=True)


# ---------------------------------------------------------------------------------------------
# Multi-rail PDN + GND loop
# ---------------------------------------------------------------------------------------------


def test_multirail_pwr_gnd_loop_and_unified_thermal() -> None:
    board = _loop_board()
    rails = [
        RailSolveSpec("5V", 5.0, 3.0, ("J1",), ("U1",), max_ir_drop_mv=150.0),
        RailSolveSpec("3V3", 3.3, 1.0, ("J1",), ("U2",), max_ir_drop_mv=20.0),
    ]
    devices = device_intents_to_heat_sources(board, [DevicePowerIntent("U1", 0.5)])
    res = solve_multirail_pdn(board, rails, device_heat_sources=devices, dx_mm=0.5)

    assert isinstance(res, MultiRailPdnResult)
    assert res.board_name == "loop" and res.ground_net == "GND"
    r5, r33 = res.rail_results
    assert r5.net == "5V" and r33.net == "3V3"

    # Mirrored GND trace == PWR trace geometry -> identical return drop, loop = 2x rail.
    assert r5.gnd_result is not None and r5.gnd_skipped_reason is None
    assert r5.gnd_result.max_ir_drop_v >= 0.0
    assert r5.gnd_result.max_ir_drop_v == pytest.approx(r5.rail_result.max_ir_drop_v, rel=1e-9)
    assert r5.loop_ir_drop_v == pytest.approx(2.0 * r5.rail_result.max_ir_drop_v, rel=1e-9)
    assert r5.rail_result.reference_voltage_v == pytest.approx(5.0)
    assert r5.gnd_result.reference_voltage_v == pytest.approx(0.0)

    # 3V3 load U2 has no GND pad -> graceful skip, loop = rail only.
    assert r33.gnd_result is None
    assert r33.gnd_skipped_reason is not None and "U2" in r33.gnd_skipped_reason
    assert r33.loop_ir_drop_v == pytest.approx(r33.rail_result.max_ir_drop_v)

    # Pass/fail against per-rail budgets; worst rail by budget utilization.
    assert r5.passed is (r5.loop_ir_drop_v * 1e3 <= 150.0)
    assert r33.loop_ir_drop_v * 1e3 > 20.0 and r33.passed is False
    assert res.worst_rail_net == "3V3"
    assert res.peak_loop_ir_drop_v == pytest.approx(max(r5.loop_ir_drop_v, r33.loop_ir_drop_v))

    # Joule bookkeeping across rails + GND, and unified thermal power balance.
    expect_joule = (
        r5.rail_result.joule_power_w + r5.gnd_result.joule_power_w + r33.rail_result.joule_power_w
    )
    assert res.total_joule_power_w == pytest.approx(expect_joule, rel=1e-12)
    assert res.total_device_power_w == pytest.approx(0.5)
    th = res.thermal_result
    assert th is not None
    assert th.total_power_w == pytest.approx(expect_joule + 0.5, rel=1e-9)
    assert res.peak_temp_c == pytest.approx(th.peak_temp_c)
    assert res.peak_temp_rise_c is not None and res.peak_temp_rise_c > 0.0
    # All solves share one grid, which matches the thermal grid.
    assert r5.rail_result.voltage_v.shape == r33.rail_result.voltage_v.shape
    assert th.temperature_c.shape == r5.rail_result.voltage_v.shape
    np.testing.assert_allclose(th.x_coords_mm, r5.rail_result.x_coords_mm)

    # Thermal hotspot sits near the loaded U1 end, and device power raises the peak.
    no_dev = solve_multirail_pdn(board, rails, dx_mm=0.5)
    assert no_dev.peak_temp_c is not None and no_dev.peak_temp_c < res.peak_temp_c
    assert th.hotspots[0].x_mm > 20.0


def test_multirail_gnd_skip_paths_and_thermal_toggle() -> None:
    rails = [RailSolveSpec("5V", 5.0, 2.0, ("J1",), ("U1",))]

    no_gnd = solve_multirail_pdn(_loop_board(with_gnd=False), rails, coupled_thermal=False)
    r = no_gnd.rail_results[0]
    assert r.gnd_result is None and "No copper" in (r.gnd_skipped_reason or "")
    assert r.loop_ir_drop_v == pytest.approx(r.rail_result.max_ir_drop_v)
    assert no_gnd.thermal_result is None and no_gnd.peak_temp_c is None
    assert no_gnd.peak_temp_rise_c is None

    disabled = solve_multirail_pdn(_loop_board(), rails, include_gnd=False, coupled_thermal=False)
    assert "include_gnd=False" in (disabled.rail_results[0].gnd_skipped_reason or "")

    unnamed = solve_multirail_pdn(_loop_board(), rails, ground_net=None, coupled_thermal=False)
    assert unnamed.rail_results[0].gnd_result is None

    # GND pads present at both ends, but the return copper is broken -> solve fails gracefully.
    broken = _loop_board()
    broken.traces = [t for t in broken.traces if t.net != "GND"]
    broken.traces.append(TraceSegment("GND", "BottomLayer", (2.0, 5.0), (10.0, 5.0), 1.0))
    res_broken = solve_multirail_pdn(broken, rails, coupled_thermal=False)
    rb = res_broken.rail_results[0]
    assert rb.gnd_result is None
    assert (rb.gnd_skipped_reason or "").startswith("GND return solve failed")


def test_multirail_gnd_plane_return_and_via_report() -> None:
    """Rail hops layers through two vias; GND is a solid bottom plane with stitching pads."""
    board = BoardGeometry(
        name="plane",
        stackup=_two_layer_stackup(),
        traces=[
            TraceSegment("5V", "TopLayer", (2.0, 5.0), (12.0, 5.0), 1.0),
            TraceSegment("5V", "BottomLayer", (12.0, 5.0), (18.0, 5.0), 1.0),
            TraceSegment("5V", "TopLayer", (18.0, 5.0), (28.0, 5.0), 1.0),
        ],
        polygons=[CopperPolygon("GND", "BottomLayer", _rect(0.0, 7.0, 30.0, 15.0))],
        vias=[
            Via("5V", 12.0, 5.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("5V", 18.0, 5.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        ],
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 10.0, 1.5, 1.5),
            Pad("U1", "2", "GND", "BottomLayer", 28.0, 10.0, 1.5, 1.5),
        ],
    )
    res = solve_multirail_pdn(
        board, [RailSolveSpec("5V", 5.0, 2.0, ("J1",), ("U1",))], dx_mm=0.5
    )
    r = res.rail_results[0]
    assert r.gnd_result is not None
    # A wide plane returns current with much less drop than the 1 mm rail trace.
    assert 0.0 < r.gnd_result.max_ir_drop_v < 0.5 * r.rail_result.max_ir_drop_v
    assert r.via_report.total_vias == 2
    assert all(a.abs_current_a == pytest.approx(2.0, rel=1e-6) for a in r.via_report.assessments)
    # Solved barrel resistance flows through to the via report (scaled to operating temp).
    solved_r = {v.via_id: v.resistance_ohm for v in r.rail_result.via_currents}
    for a in r.via_report.assessments:
        assert a.resistance_ohm >= solved_r[a.via_id]
    assert res.thermal_result is not None


def test_multirail_input_validation() -> None:
    board = _loop_board()
    with pytest.raises(ValueError, match="dx_mm"):
        solve_multirail_pdn(board, [], dx_mm=0.0)
    with pytest.raises(ValueError, match="current_a"):
        solve_multirail_pdn(board, [RailSolveSpec("5V", 5.0, -1.0, ("J1",), ("U1",))])
    with pytest.raises(ValueError, match="max_ir_drop_mv"):
        solve_multirail_pdn(
            board, [RailSolveSpec("5V", 5.0, 1.0, ("J1",), ("U1",), max_ir_drop_mv=0.0)]
        )
    with pytest.raises(ValueError, match="Rail '5V'"):
        solve_multirail_pdn(board, [RailSolveSpec("5V", 5.0, 1.0, ("J1",), ("NOPE",))])

    empty = solve_multirail_pdn(board, [], coupled_thermal=False)
    assert empty.rail_results == [] and empty.worst_rail_net is None
    assert empty.peak_loop_ir_drop_v == 0.0


# ---------------------------------------------------------------------------------------------
# Coarse-to-fine ROI refinement
# ---------------------------------------------------------------------------------------------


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
