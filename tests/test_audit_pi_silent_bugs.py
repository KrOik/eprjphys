"""PI regressions measured against conservation laws and independent analytical solutions."""

from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import box

from eprjphys.core.component_models import LoadGroupIntent, LoadStep
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment
from eprjphys.solvers import pdn_ac
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_ir_25d import (
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.gnd_return import auto_identify_gnd_noise_setup
from eprjphys.solvers.pdn_transient import step_response
from eprjphys.solvers.roi_refine import refine_dc_ir_hotspot_roi
from eprjphys.solvers.via_check import ViaLoadSpec, check_via_currents

T = 35e-6


def test_negative_supply_drops_toward_zero_and_conserves_work():
    copper = [LayerCopperSpec("T", T, copper_mask=np.ones((2, 11), dtype=bool))]

    def solve(v):
        return solve_dc_ir_25d(
            copper,
            [TerminalSpec("S", "T", (0.5, 1, 0.9, 2), voltage_v=v)],
            [TerminalSpec("U.1", "T", (10.5, 1, 0.9, 2), current_a=2)],
            bounds_mm=(0, 0, 11, 2),
            dx_mm=1,
            dy_mm=1,
            temp_c=20,
        )

    pos, neg = solve(3), solve(-3)
    dv = 2 * copper_resistivity(20) * 10 / (2 * T)
    np.testing.assert_allclose(neg.voltage_v, -pos.voltage_v)
    assert neg.sink_voltages_v["U.1"] == pytest.approx(-3 + dv)
    assert neg.max_ir_drop_v == pytest.approx(dv)
    assert neg.component_ir_drops_mv["U"] == pytest.approx(1000 * dv)
    assert neg.sink_avg_ir_drop_v == pytest.approx(dv)
    assert neg.joule_power_w == pytest.approx(2 * dv)
    assert neg.balance.passed


def test_two_opposing_copper_strips_in_one_cell_keep_unsigned_density():
    strips = [box(0, y, 12, y + 0.1) for y in (0.2, 0.7)]
    src = [
        TerminalSpec("Sl", "T", box(0, 0.2, 0.6, 0.3), voltage_v=1),
        TerminalSpec("Sr", "T", box(11.4, 0.7, 12, 0.8), voltage_v=1),
    ]
    snk = [
        TerminalSpec("Il", "T", box(11.4, 0.2, 12, 0.3), current_a=1),
        TerminalSpec("Ir", "T", box(0, 0.7, 0.6, 0.8), current_a=1),
    ]
    out = solve_dc_ir_25d(
        [LayerCopperSpec("T", T, polygons=strips)],
        src,
        snk,
        bounds_mm=(0, 0, 12, 1),
        dx_mm=1,
        dy_mm=1,
    )
    assert out.balance.passed
    np.testing.assert_allclose(
        out.current_density_a_per_mm2[0, 0, 2:-2], 1 / (0.1 * T * 1e3), rtol=1e-8
    )


def test_zero_width_endpoint_does_not_hide_adjacent_copper_density(monkeypatch):
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel

    build = CachedDCIRModel._build_density_stencil

    def with_endpoint(model):
        u, v, area, group, frac, idx, target, sign, arm_u, arm_v = build(model)
        # Add a degenerate endpoint to the first face without changing its
        # conductance, current, or the geometry of the open interval.
        return (
            np.r_[u, u[0]], np.r_[v, v[0]], np.r_[area, 0.0],
            np.r_[group, group[0]], np.r_[frac, 0.0], idx, target, sign,
            np.vstack((arm_u, arm_u[0])), np.vstack((arm_v, arm_v[0])),
        )

    monkeypatch.setattr(CachedDCIRModel, "_build_density_stencil", with_endpoint)
    with np.errstate(divide="raise", invalid="raise"):
        result = solve_dc_ir_25d(
            [LayerCopperSpec("T", T, polygons=[box(0, 0, 6, 1)])],
            [TerminalSpec("S", "T", box(0, 0, 0.9, 1), voltage_v=1)],
            [TerminalSpec("I", "T", box(5.1, 0, 6, 1), current_a=1)],
            bounds_mm=(0, 0, 6, 1), dx_mm=1, dy_mm=1,
        )
    np.testing.assert_allclose(
        result.current_density_a_per_mm2[result.active_mask], 1 / (T * 1e3), rtol=1e-7
    )


def test_one_small_face_between_large_pieces_reports_flux_throat():
    # Both cells hold half-height copper, but only a 0.05-mm seam joins them.
    geom = box(0, 0.1, 3, 0.6).union(box(3, 0.55, 6, 0.95))
    out = solve_dc_ir_25d(
        [LayerCopperSpec("T", T, polygons=[geom])],
        [TerminalSpec("S", "T", box(0, 0.1, 0.9, 0.6), voltage_v=1)],
        [TerminalSpec("I", "T", box(5, 0.55, 6, 0.95), current_a=1)],
        bounds_mm=(0, 0, 6, 1),
        dx_mm=1,
        dy_mm=1,
    )
    assert out.balance.passed
    np.testing.assert_allclose(
        out.current_density_a_per_mm2[0, 0, 2:4], 1 / (0.05 * T * 1e3), rtol=1e-7
    )


@pytest.mark.parametrize("angle", [0, 45])
def test_rotated_uniform_strip_density_is_current_over_cross_section(angle):
    width = 0.25

    def place(g):
        return translate(rotate(g, angle, origin=(0, 0)), 0.0371, 0.0219)

    out = solve_dc_ir_25d(
        [LayerCopperSpec("T", T, polygons=[place(box(0, -width / 2, 16, width / 2))])],
        [TerminalSpec("S", "T", place(box(0, -1, 1, 1)), voltage_v=1)],
        [TerminalSpec("I", "T", place(box(15, -1, 16, 1)), current_a=1)],
        dx_mm=0.5,
        dy_mm=0.5,
    )
    along = (
        np.cos(np.deg2rad(angle)) * out.x_coords_mm[None, :]
        + np.sin(np.deg2rad(angle)) * out.y_coords_mm[:, None]
    )
    middle = out.current_density_a_per_mm2[0][(along > 3) & (along < 13) & out.active_mask[0]]
    np.testing.assert_allclose(middle, 1 / (width * T * 1e3), rtol=0.05)


@pytest.mark.parametrize("hot", [20.0, 90.0])
def test_three_layer_via_loss_uses_only_loaded_span_at_reference_temperature(hot):
    layers = [
        LayerCopperSpec(n, T, copper_mask=np.ones((1, 1), bool), z_mm=z)
        for n, z in (("T", 0), ("I", 0.2), ("B", 1.6))
    ]
    result = solve_dc_ir_25d(
        layers,
        [TerminalSpec("S", "T", (0.5, 0.5, 1, 1), voltage_v=1)],
        [TerminalSpec("I", "I", (0.5, 0.5, 1, 1), current_a=0.5)],
        [ViaSpec(0.5, 0.5, 0.3, "T", "B", 0.5, via_id="V1")],
        bounds_mm=(0, 0, 1, 1),
        dx_mm=1,
        dy_mm=1,
        temp_c=hot,
    )
    (via,) = result.via_currents
    assert via.ref_temp_c == pytest.approx(hot)
    assert via.segment_currents_a["I", "B"] == pytest.approx(0, abs=1e-9)
    assert via.joule_power_w == pytest.approx(0.5**2 * via.resistance_ohm / 8)
    (row,) = check_via_currents([via], ambient_temp_c=25).assessments
    expect = (
        via.joule_power_w
        * copper_resistivity(25 + row.estimated_temp_rise_c)
        / copper_resistivity(hot)
    )
    assert row.joule_power_w == pytest.approx(expect)
    (converted,) = check_via_currents(
        [ViaLoadSpec.from_via_current(via)], ambient_temp_c=25
    ).assessments
    assert converted == row


def test_fast_150mhz_resonance_on_slow_loop_against_parallel_rlc_ramp():
    f0, inductance, quality, rise = 150e6, 2e-9, 8.0, 1e-9
    w0 = 2 * np.pi * f0
    f = np.unique(np.r_[np.geomspace(1, 1e9, 1800), np.linspace(0.8 * f0, 1.2 * f0, 500)])
    s = 2j * np.pi * f
    z = s * inductance / (1 + s / (quality * w0) + (s / w0) ** 2)
    out = step_response(f, z, 1, 1e-6 / rise, 100)
    # The causal step voltage of a parallel RLC is a damped sine. A finite
    # slew ramp averages that solution over [t-rise,t]; the regulator is
    # immaterial over a few ns (100 Hz crossover).
    alpha, wd = w0 / (2 * quality), w0 * np.sqrt(1 - 1 / (4 * quality**2))
    pole = -alpha + 1j * wd
    t = np.linspace(0, 80e-9, 40001)
    v = (
        inductance
        * w0**2
        / wd
        / rise
        * ((np.exp(pole * t) - np.exp(pole * np.maximum(0, t - rise))) / pole).imag
    )
    assert out["samples_per_rise"] >= 8
    assert out["full"]["undershoot_mv"] == pytest.approx(1e3 * v.max(), rel=0.025)
    assert out["full"]["overshoot_mv"] == pytest.approx(1e3 * v.max(), rel=0.025)
    assert min(out["full"]["voltage_mv"]) == -out["full"]["undershoot_mv"]
    assert np.all(np.diff(out["time_us"]) > 0)


@pytest.mark.parametrize(
    "distribution",
    [
        {"sink_currents": {"A": 0.75, "B": 0.25}},
        {"sink_weights": {"A": 3, "B": 1}, "total_current_a": 1},
    ],
)
def test_roi_keeps_through_hole_barrel_and_whole_board_pad_weights(distribution):
    board = BoardGeometry(
        "roi",
        stackup=[
            StackupLayer("T", 0, "copper", T),
            StackupLayer("FR4", 1, "dielectric", 0.8e-3),
            StackupLayer("B", 2, "copper", T),
        ],
        pads=[
            Pad("S", "1", "V", "Multi-Layer", 6, 2, 1, 1, 0.3),
            Pad("A", "1", "V", "B", 1, 2, 1, 1),
            Pad("B", "1", "V", "B", 11, 2, 1, 1),
        ],
        traces=[TraceSegment("V", "B", (1, 2), (11, 2), 1)],
    )
    kw = dict(source_refs=["S"], sink_refs=["A", "B"], v_source=3.0, **distribution)
    coarse = solve_dc_ir_from_board(board, "V", dx_mm=0.25, dy_mm=0.25, **kw)
    fine = refine_dc_ir_hotspot_roi(
        board, "V", coarse, center_mm=(6, 2), window_half_mm=15, fine_dx_mm=0.25, **kw
    ).fine_result
    assert fine.balance.passed
    assert fine.total_current_a == pytest.approx(1)
    assert fine.via_currents[0].abs_current_a == pytest.approx(1)
    # Integrate J across each branch away from the via and terminal spreading.
    layer = fine.layer_names.index("B")
    volts = fine.voltage_v[layer]
    for x, expected in ((3.0, -0.75), (9.0, 0.25)):
        i = np.abs(fine.x_coords_mm - x).argmin()
        net_i = np.nansum(volts[:, i] - volts[:, i + 1]) * T / copper_resistivity(25.0)
        assert net_i == pytest.approx(expected)


def test_cache_reuse_is_safe_during_parallel_eviction(monkeypatch):
    class Grid:
        def __init__(self, b, **kw):
            self.b = b
            self.use_cut_cells = kw.get("use_cut_cells", False)
            self.max_grid_cells = kw.get("max_grid_cells", 500_000)

        def check_board(self, b):
            assert self.b is b

    monkeypatch.setattr(pdn_ac, "BoardDiscretization", Grid)
    boards = [object() for _ in range(12)]
    grids = [
        Grid(b, use_cut_cells=bool(i % 2), max_grid_cells=1000 + i) for i, b in enumerate(boards)
    ]

    def check(i):
        k = i % len(boards)
        grid = pdn_ac._get_ac_discretization(boards[k], grids[k], 0.25)
        grid.check_board(boards[k])
        assert grid.use_cut_cells == grids[k].use_cut_cells
        assert grid.max_grid_cells == grids[k].max_grid_cells

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(check, range(480)))


@pytest.mark.parametrize("delta", [-0.3, 0.3])
def test_ground_scan_uses_confirmed_step_slew_on_both_edges(delta):
    from eprjphys.core.ir import Component, CopperPolygon, NetInfo

    board = BoardGeometry(
        "confirmed slew",
        stackup=[StackupLayer("T", 0, "copper", T)],
        nets={"GND": NetInfo("GND", is_ground=True), "3V3": NetInfo("3V3", is_power=True)},
        components=[
            Component("J1", "J", "T", 1, 1, value="Connector"),
            Component("U1", "U", "T", 8, 1, value="MCU"),
        ],
        polygons=[CopperPolygon("GND", "T", ((0, 0), (12, 0), (12, 5), (0, 5)))],
        pads=[
            Pad(r, p, net, "T", x, y, 1, 1)
            for r, x in (("J1", 1), ("U1", 8))
            for p, net, y in (("1", "GND", 1), ("2", "3V3", 3))
        ],
    )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[PowerRailIntent("3V3", source_refs=["J1"], load_refs=["U1"])],
        loads=[LoadGroupIntent("U1", "3V3", 0.5, load_step=LoadStep(delta, 2), confirmed=True)],
    )
    result = auto_identify_gnd_noise_setup(board, intent=intent)
    item = next(a for a in result.aggressors if a.refdes == "U1" and a.kind == "transient_load")
    assert item.waveform_source == "user"
    assert item.rise_time_ns == 150


def test_ac_via_skin_impedance_uses_mesh_plating():
    from types import SimpleNamespace

    from eprjphys.solvers.gnd_return import skin_depth_m
    from eprjphys.solvers.mesh_25d import CopperMesh

    plating = 45e-6
    layers = [
        LayerCopperSpec(name, T, z_mm=z, copper_mask=np.ones((1, 1), bool))
        for name, z in (("T", 0), ("B", 1.6))
    ]
    m = CopperMesh.from_specs(
        layers,
        [ViaSpec(0.5, 0.5, 0.3, "T", "B", 0.6, plating_m=plating)],
        bounds_mm=(0, 0, 1, 1),
        dx_mm=1,
        dy_mm=1,
    )
    board = BoardGeometry(
        "skin",
        stackup=[
            StackupLayer("T", 0, "copper", T),
            StackupLayer("FR4", 1, "dielectric", 0.0016, permittivity=4),
            StackupLayer("B", 2, "copper", T),
        ],
    )
    grid = SimpleNamespace(copper=lambda net: m, dx_mm=1.0)

    def port(i):
        return SimpleNamespace(net="N", island=("N", 0), cells=np.array([i]), weights=np.ones(1))

    freq = 100e6
    response, _ = pdn_ac._copper(
        grid, board, ["N"], "N", [(port(0), port(1))], np.array([freq]), np.zeros(1), False, 20
    )
    rdc = m.via_meta[0].segments[0].r_seg_20c
    a = plating / skin_depth_m(freq, temp_c=20) * (1 + 1j)
    assert response[0, 0, 0].real == pytest.approx(rdc * (a / np.tanh(a)).real, rel=1e-7)


def test_negative_trace_schur_mirrors_physical_terminals_and_interface():
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel, CoupledRoiConfig

    def solve(v):
        model = CachedDCIRModel.from_specs(
            [LayerCopperSpec("T", T, polygons=[box(0, 0, 12, 2)])],
            [TerminalSpec("S", "T", box(0, 0, 0.5, 2), voltage_v=v)],
            [TerminalSpec("I", "T", box(11.5, 0, 12, 2), current_a=0.25)],
            bounds_mm=(0, 0, 12, 2),
            dx_mm=0.5,
            dy_mm=0.5,
        )
        return model.solve_with_temperature(
            25, coupled_roi=CoupledRoiConfig(rois=((4, 0, 8, 2),), factor=2)
        )

    pos, neg = solve(3), solve(-3)
    np.testing.assert_allclose(neg.voltage_v, -pos.voltage_v)
    p, n = pos.roi_refinement.rois[0], neg.roi_refinement.rois[0]
    np.testing.assert_allclose(n.interface_voltages_v, -np.asarray(p.interface_voltages_v))
    np.testing.assert_allclose(n.interface_currents_a, -np.asarray(p.interface_currents_a))
    assert neg.balance.passed and neg.max_ir_drop_v == pytest.approx(pos.max_ir_drop_v)


@pytest.mark.parametrize("trace", [False, True])
def test_nonuniform_via_temperatures_use_distinct_power_and_resistance_references(trace):
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel

    layers = [
        LayerCopperSpec(n, T, copper_mask=np.ones((1, 1), bool), z_mm=z)
        for n, z in (("T", 0), ("I", 0.2), ("B", 1.6))
    ]
    model = CachedDCIRModel.from_specs(
        layers,
        [TerminalSpec("S", "T", (0.5, 0.5, 1, 1), voltage_v=1)],
        [
            TerminalSpec("I", "I", (0.5, 0.5, 1, 1), current_a=0.5),
            TerminalSpec("B", "B", (0.5, 0.5, 1, 1), current_a=0.2),
        ],
        [ViaSpec(0.5, 0.5, 0.3, "T", "B", 0.5, via_id="V1")],
        bounds_mm=(0, 0, 1, 1),
        dx_mm=1,
        dy_mm=1,
    )
    from eprjphys.solvers.dc_types import ContactCalibration

    (via,) = model.solve_with_temperature(
        np.array([100.0, 80.0, 20.0]).reshape(3, 1, 1),
        contact_calibration=ContactCalibration(vias=False) if trace else None,
    ).via_currents
    r20 = np.array([seg.r_seg_20c for seg in model.via_meta[0].segments])
    weights = np.array([0.7**2, 0.2**2]) * r20
    assert via.ref_temp_c == pytest.approx(np.average([90, 50], weights=weights))
    assert via.resistance_ref_temp_c == pytest.approx(np.average([90, 50], weights=r20))
    (row,) = check_via_currents([via]).assessments
    factor = copper_resistivity(25 + row.estimated_temp_rise_c) / copper_resistivity(20)
    assert row.joule_power_w == pytest.approx(sum(weights) * factor)
    assert row.resistance_ohm == pytest.approx(sum(r20) * factor)
