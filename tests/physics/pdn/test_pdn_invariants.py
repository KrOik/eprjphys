"""PDN LDO local-ground conservation, Smith target and scope limits, AC/transient, IC
derating, multi-rail loops, and power-tree invariants."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest
from scipy.sparse import csr_matrix

from eprjphys.core.capacitor_derating import derate_capacitor
from eprjphys.core.intent import (
    BoostSpec,
    BuckSpec,
    DevicePowerIntent,
    PhasePinSpec,
    PinGroup,
    PowerIntent,
    PowerRailIntent,
    SeriesLinkIntent,
    draft_power_intent_from_board,
    power_intent_from_dict,
)
from eprjphys.core.intent import (
    LoadGroupIntent as Load,
)
from eprjphys.core.intent import (
    RegulatorIntent as Reg,
)
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    ThermalEdgeClamp,
    TraceSegment,
    Via,
)
from eprjphys.core.pinout import PinRecord, ProjectPinNetlist
from eprjphys.core.power_components import (
    _CHIPS,
    converter_defaults,
    identify_converter,
    is_power_switch_part,
    output_voltage,
    parse_fixed_ldo_voltage,
    parse_isolated_module_voltages,
    voltage,
)
from eprjphys.core.power_draft import _load, _source, infer_power
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.topology_parts import Part, fuse_parts
from eprjphys.core.units import CU_ALPHA_20C, oz_to_m
from eprjphys.solvers import (
    IPC2152_TEST_BOARD_PROPS,
    IPC2152_TEST_BOARD_THICKNESS_MM,
    HeatSourceSpec,
    LdoSpec,
    MultiRailPdnResult,
    RailSolveSpec,
    ResistiveBridgeSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ViaCurrentResult,
    copper_resistivity,
    dc_ir_core,
    device_intents_to_heat_sources,
    impedance,
    pdn_ac,
    solve_dc_ir_from_board,
    solve_multirail_pdn,
    solve_thermal_25d,
    xs_field_2d,
)
from eprjphys.solvers.pdn_ac import cavity_frequency_hz, mask_verdict, smith_target
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets, power_flow
from eprjphys.solvers.pdn_transient import closed_loop, scope_filter, step_response
from eprjphys.solvers.power_tree import solve_power_tree, tree_entries

pytestmark = pytest.mark.analytical


# ===========================================================================
# Source: test_pdn_network.py
# ===========================================================================


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def _board():
    return BoardGeometry(
        "pdn",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
    )


def _line(board, net, x1, x2, y, first, last, layer="Top"):
    board.traces.append(TraceSegment(net, layer, (x1, y), (x2, y), 1.0))
    for ref, x in ((first, x1), (last, x2)):
        board.pads.append(Pad(ref, net, net, layer, x, y, 0.4, 0.4))


def _shared():
    board = _board()
    _line(board, "5V", 1.0, 16.0, 1.0, "J", "A")
    _line(board, "3V3", 1.0, 16.0, 3.0, "J", "B")
    _line(board, "GND", 1.0, 7.0, 5.0, "J", "G")
    _line(board, "GND", 7.0, 16.0, 5.0, "H", "A", "Bot")
    board.pads.append(Pad("B", "0", "GND", "Bot", 13.0, 5.0, 0.4, 0.4))
    board.vias.append(Via("GND", 7.0, 5.0, 0.3, 0.6, "Top", "Bot"))
    rails = [
        RailSolveSpec("5V", 5.0, 1.0, ("J",), ("A",), duty_cycle=0.5),
        RailSolveSpec("3V3", 3.3, 2.0, ("J",), ("B",), duty_cycle=0.5),
    ]
    return board, rails


def _series():
    board = _board()
    _line(board, "VIN", 1.0, 10.0, 2.0, "J", "FB")
    _line(board, "VCC", 11.0, 20.0, 2.0, "FB", "U")
    _line(board, "GND", 1.0, 10.0, 4.0, "J", "NT")
    _line(board, "AGND", 11.0, 20.0, 4.0, "NT", "U")
    rails = [
        RailSolveSpec("VIN", 5.0, 0.0, ("J",)),
        RailSolveSpec("VCC", 5.0, 1.0, (), ("U",), return_net="AGND"),
    ]
    bridges = [
        ResistiveBridgeSpec("FB", "VIN", "VCC", 0.03),
        ResistiveBridgeSpec("NT", "GND", "AGND"),
    ]
    return board, rails, bridges


def test_one_factor_per_net_concurrent_ground_cross_work_and_via(monkeypatch):
    board, rails = _shared()
    real = dc_ir_core.splu
    sizes = []

    def count(matrix):
        sizes.append(matrix.shape)
        return real(matrix)

    monkeypatch.setattr(dc_ir_core, "splu", count)
    both = solve_multirail_pdn(board, rails, dx_mm=1, coupled_thermal=False)
    assert len(sizes) == 3
    a, b = both.rail_results
    ground = a.gnd_result
    assert ground is b.gnd_result is both.net_results["GND"]
    assert ground.total_current_a == pytest.approx(3)
    assert ground.via_currents[0].abs_current_a == pytest.approx(3)
    assert a.gnd_via_report is b.gnd_via_report
    assert all(r.balance.passed for r in both.net_results.values())
    single = [solve_multirail_pdn(board, [rail], dx_mm=1, coupled_thermal=False) for rail in rails]
    g1, g2 = [r.net_results["GND"] for r in single]
    np.testing.assert_allclose(ground.voltage_v, g1.voltage_v + g2.voltage_v, atol=1e-11)
    assert ground.joule_power_w > g1.joule_power_w + g2.joule_power_w
    assert both.total_joule_power_w == pytest.approx(
        sum(r.joule_power_w for r in both.net_results.values())
    )
    ga = a.component_ground_contributions_mv["A"]
    gb = b.component_ground_contributions_mv["B"]
    assert ga["3V3"] == pytest.approx(2 * gb["5V"])  # transfer resistance reciprocity
    assert ga["5V"] == pytest.approx(g1.component_ir_drops_mv["A"])
    assert a.component_loop_margin_mv["A"] == pytest.approx(
        a.budget_mv - a.rail_result.component_ir_drops_mv["A"] - sum(ga.values())
    )
    assert b.component_loop_margin_mv["B"] == pytest.approx(
        single[1].rail_results[0].component_loop_margin_mv["B"] - gb["5V"]
    )


@pytest.mark.parametrize("rho,via_peak", [(-1, 2.0), (0.0, 3.0), (1.0, 3.0)])
def test_activity_support_statistics_and_shared_via(rho, via_peak):
    board, rails = _shared()
    solved = solve_multirail_pdn(
        board,
        rails,
        dx_mm=1,
        coupled_thermal=False,
        activity_correlation=np.array([[1, rho], [rho, 1]]),
    )
    a = solved.rail_results[0]
    env = a.component_loop_envelope["A"]
    cross = a.component_ground_contributions_mv["A"]["3V3"]
    own = a.budget_mv - a.component_loop_margin_mv["A"] - cross
    assert env.mean_mv == pytest.approx(0.5 * (own + cross))
    assert env.std_mv == pytest.approx(0.5 * np.sqrt(own**2 + cross**2 + 2 * rho * own * cross))
    assert env.worst_mv == pytest.approx(own if rho == -1 else own + cross)
    assert a.worst_component_loop_margin_mv["A"] == pytest.approx(a.budget_mv - env.worst_mv)
    assert env.worst_active_nets == (("5V",) if rho == -1 else ("5V", "3V3"))
    assert max(solved.worst_via_current_a["GND"].values()) == pytest.approx(via_peak)


def test_opposite_source_return_pairs_cancel_and_worst_case_is_not_all_on():
    board, rails = _shared()
    # Reverse the second return pair across the entire common path.
    board.pads = [p for p in board.pads if p.refdes != "B" or p.net != "GND"]
    board.pads.extend(
        [
            Pad("J2", "0", "GND", "Bot", 16.0, 5.0, 0.4, 0.4),
            Pad("B", "0", "GND", "Top", 1.0, 5.0, 0.4, 0.4),
        ]
    )
    board.pads = [
        replace(p, refdes="J2") if p.net == "3V3" and p.refdes == "J" else p for p in board.pads
    ]
    rails[1] = replace(rails[1], current_a=1.0, source_refs=("J2",))
    result = solve_multirail_pdn(board, rails, dx_mm=1, coupled_thermal=False)
    gnd = result.net_results["GND"]
    assert gnd.joule_power_w == pytest.approx(0.0, abs=1e-20)
    assert max(result.worst_via_current_a["GND"].values()) == pytest.approx(1.0)
    for r, ref in zip(result.rail_results, ("A", "B"), strict=True):
        assert r.component_loop_margin_mv[ref] > r.worst_component_loop_margin_mv[ref]
        assert r.component_loop_envelope[ref].worst_active_nets == (r.net,)


def test_partial_ground_no_redistribution_or_invented_margin():
    board, rails = _shared()
    board.pads.append(Pad("X", "1", "5V", "Top", 10.0, 1.0, 0.4, 0.4))
    rails[0] = replace(rails[0], sink_refs=("A", "X"))
    result = solve_multirail_pdn(board, rails, dx_mm=1, coupled_thermal=False)
    a = result.rail_results[0]
    assert set(a.component_loop_margin_mv) == {"A"}
    assert "X" in a.gnd_skipped_reason
    assert a.gnd_result.via_currents[0].abs_current_a == pytest.approx(2.5)


def test_series_bead_and_split_ground_tie_have_no_false_fixed_nodes():
    board, rails, bridges = _series()
    result = solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1)
    fb, nt = result.bridge_results.values()
    assert fb.input_current_a == pytest.approx(1.0)
    assert fb.input_voltage_v - fb.output_voltage_v == pytest.approx(0.03)
    assert nt.output_current_a == pytest.approx(-1.0)
    assert nt.input_voltage_v == pytest.approx(nt.output_voltage_v)
    assert nt.input_voltage_v > 0
    assert result.schur_size == 6 and result.schur_residual < 1e-10
    assert all(r.balance.passed for r in result.net_results.values())
    assert result.total_joule_power_w == pytest.approx(
        sum(r.joule_power_w for r in result.net_results.values()) + 0.03
    )
    assert result.thermal_result.total_power_w == pytest.approx(result.total_joule_power_w)
    vcc = result.rail_results[1]
    # Sole 1 A load means total loss (W) equals complete voltage drop (V).
    assert vcc.component_loop_margin_mv["U"] == pytest.approx(50 - result.total_joule_power_w * 1e3)
    with pytest.raises(ValueError, match="supply or bridge"):
        solve_multirail_pdn(board, rails, bridges=[bridges[1]], dx_mm=1)


def test_parallel_shunts_and_upstream_copper_share_actual_load():
    board, rails, bridges = _series()
    board.pads.extend([replace(p, refdes="R") for p in board.pads if p.refdes == "FB"])
    bridges.append(ResistiveBridgeSpec("R", "VIN", "VCC", 0.06))
    solved = solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1, coupled_thermal=False)
    assert solved.bridge_results["FB"].input_current_a == pytest.approx(2 / 3)
    assert solved.bridge_results["R"].input_current_a == pytest.approx(1 / 3)
    assert solved.net_results["VIN"].source_current_a == pytest.approx(1)
    assert solved.total_joule_power_w == pytest.approx(
        0.02 + sum(r.joule_power_w for r in solved.net_results.values())
    )


def test_ldo_senses_local_ground_and_conserves_power():
    board, rails, bridges = _series()
    board.pads.append(Pad("FB", "3", "GND", "Top", 9.0, 4.0, 0.4, 0.4))
    bridges[0] = LdoSpec("FB", "VIN", "VCC", 3.3, quiescent_current_a=0.01, dropout_v=0.2)
    rails[1] = replace(rails[1], voltage_v=3.3)
    result = solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1)
    ldo = result.bridge_results["FB"]
    assert ldo.input_current_a == pytest.approx(1.01)
    assert ldo.output_current_a == pytest.approx(1.0)
    assert ldo.ground_voltage_v > 0
    assert ldo.output_voltage_v - ldo.ground_voltage_v == pytest.approx(3.3)
    assert ldo.headroom_v == pytest.approx(ldo.input_voltage_v - ldo.output_voltage_v - 0.2)
    assert result.net_results["GND"].source_current_a == pytest.approx(1.01)
    assert ldo.power_w == pytest.approx(result.total_device_power_w)
    effective = 3.3 - (50 - result.rail_results[1].component_loop_margin_mv["U"]) * 1e-3
    assert result.thermal_result.total_power_w == pytest.approx(1.01 * 5 - effective)
    bridges[0] = replace(bridges[0], dropout_v=2.0)
    with pytest.raises(ValueError, match="dropout"):
        solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1)


def test_accelerated_shared_thermal_matches_tight_picard_with_nonlinear_boundaries():
    board, rails = _shared()
    opts = dict(
        dx_mm=1,
        bidirectional=True,
        thermal_props=ThermalMaterialProps(use_temp_dependent_convection=True),
    )
    fast = solve_multirail_pdn(board, rails, **opts)
    # Compare iteration counts at equal tolerance. The tighter Picard run below
    # is an accuracy reference, not a benchmark for the cost of convergence.
    unaccelerated = solve_multirail_pdn(board, rails, **opts, anderson_depth=0, spectral_steps=0)
    plain = solve_multirail_pdn(
        board, rails, **opts, tol_c=1e-5, anderson_depth=0, spectral_steps=0
    )
    assert fast.converged and unaccelerated.converged and plain.converged
    assert 2 <= fast.iterations < unaccelerated.iterations < plain.iterations
    assert fast.coupling.trace[-2].max_delta_t_c > 0.01
    assert fast.coupling.trace[-1].max_delta_t_c <= 0.01
    assert 0 < fast.jacobian_spectral_radius < 1
    assert fast.coupling.spectral_probes <= 3
    assert (
        fast.thermal_result.boundary_converged and fast.thermal_result.heat_balance_error_w < 1e-8
    )
    assert fast.total_joule_power_w > fast.coupling.trace[0].joule_power_w
    assert fast.thermal_result.total_power_w == pytest.approx(fast.total_joule_power_w)
    np.testing.assert_allclose(
        fast.thermal_result.temperature_c, plain.thermal_result.temperature_c, atol=0.002
    )
    assert fast.net_results["GND"].joule_power_w == pytest.approx(
        plain.net_results["GND"].joule_power_w, rel=5e-5
    )
    assert not fast.thermal_runaway_risk


def _tiny():
    board = BoardGeometry(
        "one edge",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        polygons=[CopperPolygon("V", "Top", ((0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)))],
        pads=[
            Pad("J", "1", "V", "Top", 0.5, 0.5, 0.2, 0.2),
            Pad("A", "1", "V", "Top", 1.5, 0.5, 0.2, 0.2),
        ],
    )
    return board, RailSolveSpec("V", 5.0, 1.0, ("J",), ("A",))


@pytest.mark.parametrize("gain", [0.35, 1.2])
def test_feedback_spectral_radius_against_rank_one_analytic_map(gain):
    board, rail = _tiny()
    opts = dict(
        dx_mm=1,
        ambient_temp_c=20.0,
        include_gnd=False,
        thermal_props=ThermalMaterialProps(include_radiation=False),
    )
    cold = solve_multirail_pdn(board, [rail], **opts)
    # One edge, equal heat split, linear cooling. Only the average of the two copper
    # temperatures changes R. The only nonzero eigenvalue is alpha*mean(cold rise).
    mask = cold.net_results["V"].copper_mask
    assert mask.sum() == 2
    rise = cold.thermal_result.temp_rise_c[mask].mean()
    rail = replace(rail, current_a=np.sqrt(gain / (CU_ALPHA_20C * rise)))
    result = solve_multirail_pdn(
        board,
        [rail],
        **opts,
        bidirectional=True,
        max_iter=3 if gain < 1 else 1,
        max_safe_temp_c=1000.0,
    )
    assert result.jacobian_spectral_radius == pytest.approx(gain, rel=1e-5)
    assert result.thermal_runaway_risk is (gain >= 1.0)
    assert result.converged is (gain < 1.0)
    if gain < 1:
        assert result.peak_temp_rise_c == pytest.approx(gain / (CU_ALPHA_20C * (1 - gain)))
    else:
        assert result.coupling.stop_reason == "max_iter"
        assert result.peak_temp_c < 1000.0


def test_invalid_duties_correlations_and_parameters():
    board, rails = _shared()
    with pytest.raises(ValueError, match="duty_cycle"):
        solve_multirail_pdn(board, [replace(rails[0], duty_cycle=2.0)])
    with pytest.raises(ValueError, match="Infeasible"):
        solve_multirail_pdn(
            board,
            [replace(rails[0], duty_cycle=0.8), rails[1]],
            activity_correlation=[[1, -1], [-1, 1]],
        )
    with pytest.raises(ValueError, match="bidirectional"):
        solve_multirail_pdn(board, rails, coupled_thermal=False, bidirectional=True)
    with pytest.raises(ValueError, match="resistance"):
        solve_multirail_pdn(board, rails, bridges=[ResistiveBridgeSpec("X", "A", "B", -1.0)])


@pytest.mark.parametrize("circuit", ["via", "ldo", "parallel"])
def test_heat_jacobian_matches_full_central_difference(circuit):
    from eprjphys.solvers.pdn_network import BoardDiscretization, PdnNetwork

    if circuit == "via":
        board, rails = _shared()
        bridges = []
    else:
        board, rails, bridges = _series()
        if circuit == "ldo":
            board.pads.append(Pad("FB", "3", "GND", "Top", 9.0, 4.0, 0.4, 0.4))
            bridges[0] = LdoSpec("FB", "VIN", "VCC", 3.3, quiescent_current_a=0.01)
            rails[1] = replace(rails[1], voltage_v=3.3)
        else:
            # Non-coincident ports make the split depend on local copper temperature.
            board.pads += [
                Pad("R", "1", "VIN", "Top", 7.0, 2.0, 0.4, 0.4),
                Pad("R", "2", "VCC", "Top", 14.0, 2.0, 0.4, 0.4),
            ]
            bridges.append(ResistiveBridgeSpec("R", "VIN", "VCC", 0.01))
    network = PdnNetwork(
        board, BoardDiscretization(board, 1), rails, "GND", True, bridges, 0, "auto"
    )
    rng = np.random.default_rng(4)
    temp = rng.uniform(20.0, 60.0, network.shape)
    direction = rng.normal(size=network.shape)
    dc = network.solve(temp)
    analytic = network.heat_derivative(dc, temp, direction)
    eps = 0.01
    fd = (
        network.solve(temp + direction * eps).heat_w - network.solve(temp - direction * eps).heat_w
    ) / (2 * eps)
    np.testing.assert_allclose(analytic, fd, rtol=1e-5, atol=1e-11)


def test_shared_load_two_rails_and_zero_duty():
    board, rails = _shared()
    board.pads = [replace(p, refdes="A") if p.refdes == "B" else p for p in board.pads]
    rails[1] = replace(rails[1], sink_refs=("A",), duty_cycle=0.0)
    solved = solve_multirail_pdn(board, rails, dx_mm=1, coupled_thermal=False)
    a, b = solved.rail_results
    assert a.gnd_result is b.gnd_result
    assert a.gnd_result.balance.passed
    assert a.gnd_result.total_current_a == pytest.approx(3.0)
    assert max(solved.worst_via_current_a["GND"].values()) == pytest.approx(1.0)
    assert a.component_loop_envelope["A"].worst_active_nets == ("5V",)
    assert b.worst_component_loop_margin_mv == {}


def test_ground_islands_do_not_borrow_another_source():
    board, rails = _shared()
    board.vias.clear()
    board.pads += [Pad("J2", "0", "GND", "Bot", 8.0, 5.0, 0.4, 0.4)]
    board.pads = [
        replace(p, refdes="J2") if p.net == "3V3" and p.refdes == "J" else p for p in board.pads
    ]
    rails[1] = replace(rails[1], source_refs=("J2",))
    solved = solve_multirail_pdn(board, rails, dx_mm=1, coupled_thermal=False)
    a, b = solved.rail_results
    assert a.gnd_result is None and a.component_loop_margin_mv == {}
    assert b.gnd_result.total_current_a == pytest.approx(2.0)
    assert b.gnd_result.balance.passed


def test_bridge_errors_and_missing_downstream_ground():
    board, rails, bridges = _series()
    board.pads = [p for p in board.pads if not (p.net == "AGND" and p.refdes == "U")]
    result = solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1, coupled_thermal=False)
    assert result.rail_results[1].component_loop_margin_mv == {}
    assert result.net_results["GND"].balance.passed
    assert result.net_results["GND"].joule_power_w == pytest.approx(0.0)
    board.pads.extend([replace(p, refdes="NT2") for p in board.pads if p.refdes == "NT"])
    bridges.append(ResistiveBridgeSpec("NT2", "AGND", "GND"))
    with pytest.raises(ValueError, match="Singular"):
        solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1)


def test_pdn_telemetry_only_uses_static_stage_names(monkeypatch):
    from eprjphys.core.telemetry import get_telemetry_tracker

    board, rails, bridges = _series()
    tracker = get_telemetry_tracker()
    assert not tracker.is_enabled
    calls = []

    def record(event, **kwargs):
        calls.append((event, kwargs))

    monkeypatch.setattr(tracker, "track", record)
    solve_multirail_pdn(board, rails, bridges=bridges, dx_mm=1, bidirectional=True)
    assert [x for x, _ in calls] == [
        "solver.multirail_pdn",
        "solver.pdn_schur",
        "solver.pdn_feedback",
    ]
    assert all(
        set(info) == {"surface", "status"} and info["surface"] == "solver" for _, info in calls
    )


def test_three_rail_joint_support_excludes_triple_even_when_every_pair_can_overlap():
    board, rails = _shared()
    _line(board, "1V2", 1.0, 16.0, 7.0, "J", "C")
    board.pads.append(Pad("C", "0", "GND", "Bot", 10.0, 5.0, 0.4, 0.4))
    rails.append(RailSolveSpec("1V2", 1.2, 3.0, ("J",), ("C",), duty_cycle=0.5))
    # E[(sum(X)-1)*(sum(X)-2)] = 0. All allowed states have one or two active loads.
    rho = np.full((3, 3), -1 / 3)
    np.fill_diagonal(rho, 1)
    result = solve_multirail_pdn(
        board, rails, dx_mm=1, coupled_thermal=False, activity_correlation=rho
    )
    assert result.net_results["GND"].via_currents[0].abs_current_a == pytest.approx(6.0)
    assert max(result.worst_via_current_a["GND"].values()) == pytest.approx(5.0)
    for rail in result.rail_results:
        env = next(iter(rail.component_loop_envelope.values()))
        assert len(env.worst_active_nets) == 2 and rail.net in env.worst_active_nets


def test_thermal_limit_returns_last_consistent_pair_without_claiming_convergence():
    board, rails = _shared()
    result = solve_multirail_pdn(
        board, rails, dx_mm=1, bidirectional=True, max_safe_temp_c=26.0, spectral_steps=0
    )
    assert not result.converged and result.thermal_runaway_risk
    assert result.coupling.stop_reason == "temperature_limit" and result.iterations == 1
    assert result.total_joule_power_w == pytest.approx(result.thermal_result.total_power_w)
    assert result.jacobian_spectral_radius is None


# ===========================================================================
# Source: test_pdn_ac_and_transient.py
# ===========================================================================


def test_target_cavity_and_mask():
    z, hz = smith_target([50, 40], -10, 5, 2, 10)
    assert z == pytest.approx(0.0175)
    assert hz == pytest.approx(5e6 / np.pi)
    assert cavity_frequency_hz(0.1, 0.1, 4) == pytest.approx(749481145.0)
    result = mask_verdict(
        np.array([1, 10, 100]), np.array([100, 0.1, 0.2]), [[1, 0.1], [100, 0.4]], 10
    )
    assert result["margin_db"] == pytest.approx(6.0205999)


def test_step_filter_low_and_high_limits():
    assert 20 * np.log10(abs(scope_filter(2e7))) == pytest.approx(-3.0102999566)
    assert closed_loop(0, 0.05, 1e5, 60, 0.01) == pytest.approx(0.01)
    assert closed_loop(1e10, 0.05, 1e5, 60, 0.01) == pytest.approx(0.05)
    f = np.geomspace(10, 1e9, 100)
    out = step_response(f, np.full_like(f, 0.01), 2, 2, 1e5, load_line_ohm=0.01)
    assert out["full"]["undershoot_mv"] == pytest.approx(20, abs=1e-6)
    result = step_response(f, 2j * np.pi * f * 1e-9, 1, 100, 1e4)
    assert result["full"]["undershoot_mv"] == pytest.approx(100, rel=0.15)


# ===========================================================================
# Source: test_pdn_ic_derating.py
# ===========================================================================


def test_derating_and_mask():
    cap = Component("C1", "c", "F", 1, 0, footprint="0402", value="10uF X5R 6.3V")
    result = derate_capacitor(cap, 10e-6, 3.3)
    assert 0 < result["effective_f"] < 10e-6
    assert (
        derate_capacitor(Component("C2", "c", "F", 0, 0, value="100p C0G"), 1e-10, 5)["effective_f"]
        == 1e-10
    )
    board = BoardGeometry(
        "decap",
        stackup=[StackupLayer("F", 0, "copper", 35e-6)],
        components=[cap],
        pads=[
            Pad(ref, str(i), net, "F", i, 0, 0.4, 0.4)
            for i, (ref, net) in enumerate([("U1", "VDD"), ("C1", "VDD"), ("C1", "GND")])
        ],
    )
    intent = power_intent_from_dict(
        dict(
            rails=[dict(net="VDD", load_refs=["U1"], nominal_voltage_v=3.3, max_current_a=1)],
            c_at_bias={"C1": 4e-6},
        )
    )
    info = evaluate_pdn_targets(board, intent, ripple_pct=3, step_a=0.5)["ics"][0]
    assert info["target_ohm"][0] == pytest.approx(0.198)
    assert info["capacitors"][0]["capacitance_nf"] == 4000
    assert info["violations"]

    grouped = power_intent_from_dict(
        dict(
            regulators=[dict(refdes="U9", output_net="VDD", voltage_v=3.3)],
            loads=[dict(refdes="U1", net="VDD", current_a=0.5)],
            c_at_bias={"C1": 4e-6},
        )
    )
    repeated = evaluate_pdn_targets(board, grouped, ripple_pct=3)["ics"][0]
    assert repeated["target_ohm"] == info["target_ohm"]
    assert repeated["z_ohm"] == info["z_ohm"]
    assert not grouped.rails


def test_switcher_power_and_cycle():
    rails = [
        PowerRailIntent("vin", 12, 0),
        PowerRailIntent("v5", 5, 0.1),
        PowerRailIntent("v9", 9, 1),
    ]
    converters = [BuckSpec("U1", "vin", "v5", None, 0.002), BoostSpec("U2", "v5", "v9", 0.9)]
    out, losses = power_flow(rails, converters)
    assert out[0].max_current_a == pytest.approx(10.5 / (12 * 0.85) + 0.002)
    assert losses[1]["source"] == "estimate"
    assert sum(device["loss_w"] for device in losses) == pytest.approx(
        out[0].max_current_a * 12 - 9.5
    )
    assert rails[0].max_current_a == 0
    with pytest.raises(ValueError, match="Cycle"):
        power_flow(rails, [*converters, BoostSpec("U3", "v9", "vin")])


# ===========================================================================
# Source: test_pdn_impedance_performance.py
# ===========================================================================


def test_wide_contact_and_source_are_linear_size_and_schur_equivalent():
    n = 930
    inc = np.zeros((n, 3))
    inc[0, 0] = 1
    inc[:, 1] = 1 / n
    inc[-2:, 2] = [-1, 1]
    base = np.array([0, 100, 50])
    contact = np.full((1, n), -1 / (n - 1))
    contact[0, 0] = 1
    rhs, fixed = pdn_ac._stamp_port_branches(inc, base, csr_matrix(contact))
    assert fixed.shape == (n + 2, n + 2)
    assert fixed.nnz <= 4 * n + 6
    np.testing.assert_array_equal(rhs[:n], inc)
    assert not rhs[n:].any()
    for z in (1e-5 + 2e-6j, 0.3 + 1.5j):
        # Test the action of the Schur complement without building a dense reference.
        v = np.linspace(-1, 2, n)
        currents = np.array([(contact @ v)[0] / z, (inc[:, 1] @ v) * base[1]])
        matrix = fixed.astype(complex)
        matrix[n, n] = -z
        actual = matrix @ np.r_[v, currents]
        expected = inc @ (base * (inc.T @ v)) + contact.T @ ((contact @ v) / z)
        np.testing.assert_allclose(actual[:n], expected, rtol=1e-12, atol=1e-10)
        np.testing.assert_allclose(actual[n:], 0, atol=1e-12)


@pytest.mark.parametrize("ports", [slice(0, 1), slice(-2, None)])
def test_selected_pdn_response_keeps_other_port_loading_across_batches(ports):
    n = 16
    anchors = np.array([1e5, 1e6, 1e7, 1e8])
    freq = np.geomspace(1e5, 1e8, 2201)
    # Exercise both RL and admittance intervals.
    matrix = np.eye(n) + np.full((n, n), 0.02)
    cu = matrix * (0.12 + 1j * np.array([0.01, 0.1, 1, -0.5]))[:, None, None]
    delta = (1 + 1j * freq[:, None] / 1e6) * np.arange(n)
    full = pdn_ac._interpolate_copper_response(freq, anchors, cu, delta)
    selected = pdn_ac._interpolate_copper_response(freq, anchors, cu, delta, ports=ports)
    np.testing.assert_allclose(selected, full[:, ports, ports], rtol=1e-12, atol=1e-13)


def test_scan_cache_distinguishes_section_material_geometry_backend_and_resolution(monkeypatch):
    calls = []

    def solve(xs, **kwargs):
        calls.append((xs, kwargs))
        return {"z0_ohm": len(calls)}

    cache = impedance._scan_field_section
    cache.cache_clear()
    monkeypatch.setattr(xs_field_2d, "solve_cross_section", solve)
    xs = xs_field_2d.CrossSection2D(0.17, 0.12, gap_mm=0.15)
    try:
        assert cache(xs, "fvm", 6) == cache(replace(xs), "fvm", 6)
        cache(replace(xs, gap_mm=0.15000001), "fvm", 6)
        cache(replace(xs, er=4.1), "fvm", 6)
        cache(xs, "fem", 6)
        cache(xs, "fvm", 7)
        assert len(calls) == 5
    finally:
        cache.cache_clear()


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
    res = solve_multirail_pdn(board, [RailSolveSpec("5V", 5.0, 2.0, ("J1",), ("U1",))], dx_mm=0.5)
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


# ===========================================================================
# Source: test_power_tree_advanced.py
# ===========================================================================


def make_board(lines):
    board = BoardGeometry("coupon", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    for y, (net, refs) in enumerate(lines.items()):
        board.traces.append(TraceSegment(net, "Top", (0, 2 * y), (10, 2 * y), 0.5))
        for j, (name, x) in enumerate(refs):
            board.pads.append(Pad(name, str(j + 1), net, "Top", x, 2 * y, 0.5, 0.5))
    return board


@pytest.mark.parametrize(
    ("confirmed", "fixed_currents", "expected"),
    [
        (False, {}, {"AUX": 1 / 3}),
        (True, {}, {"D": 2 / 3, "AUX": 1 / 3}),
        (False, {"D.2": 0.02}, {"D": 0.02, "AUX": 0.49}),
        (False, {"D": 0.03}, {"D": 0.03, "AUX": 0.97}),
    ],
)
def test_legacy_rail_does_not_repeat_converter_input(confirmed, fixed_currents, expected):
    board = make_board({"VIN": [("J", 0), ("D", 3), ("D", 3.5), ("AUX", 8)]})
    intent = PowerIntent(
        regulators=[Reg("J", "VIN", 5), Reg("D", "OUT", 3.3, "ldo", "VIN")],
        loads=[Load("U", "OUT", 0.035)],
        rails=[
            PowerRailIntent(
                "VIN",
                5,
                1.0,
                ["J"],
                ["D", "AUX"],
                confirmed=confirmed,
                sink_currents=fixed_currents,
            )
        ],
    )
    _, loads = tree_entries(board, intent)
    assert {load.refdes: load.current_a for load in loads if load.net == "VIN"} == pytest.approx(
        expected
    )
    assert [(load.refdes, load.current_a) for load in loads if load.net == "OUT"] == [("U", 0.035)]


def test_legacy_rail_with_only_converter_input_needs_no_fixed_current():
    intent = PowerIntent(
        regulators=[Reg("J", "VIN", 5), Reg("D", "OUT", 3.3, "ldo", "VIN")],
        loads=[Load("U", "OUT", 0.035)],
        rails=[PowerRailIntent("VIN", 5, source_refs=["J"], load_refs=["D"])],
    )
    _, loads = tree_entries(make_board({"VIN": [("J", 0), ("D", 10)]}), intent)
    assert [(load.refdes, load.net) for load in loads] == [("U", "OUT")]


@pytest.mark.parametrize("isolated", [False, True])
def test_converter_efficiency_and_isolation(isolated):
    g = "ISO" if isolated else "GND"
    primary = [("J", 0), ("B", 3)]
    secondary = [("B", 3), ("D", 6), ("U", 10)]
    board = make_board(
        {
            "VIN": [("J", 0), ("B", 3)],
            "VM": [("B", 3), ("D", 6)],
            "OUT": [("D", 6), ("U", 10)],
            "GND": primary if isolated else primary + secondary[1:],
        }
    )
    if isolated:
        board = make_board(
            {
                "VIN": [("J", 0), ("B", 3)],
                "VM": [("B", 3), ("D", 6)],
                "OUT": [("D", 6), ("U", 10)],
                "GND": primary,
                "ISO": secondary,
            }
        )
    intent = PowerIntent(
        regulators=[
            Reg("J", "VIN", 12),
            Reg(
                "B",
                "VM",
                3.3,
                "isolated" if isolated else "switcher",
                "VIN",
                output_ground_net=g,
                efficiency_pct=88,
            ),
            Reg(
                "D",
                "OUT",
                1.8,
                "ldo",
                "VM",
                input_ground_net=g,
                output_ground_net=g,
                quiescent_current_a=0.01,
            ),
        ],
        loads=[Load("U", "OUT", 0.5, g)],
    )
    dc = solve_power_tree(board, intent, dx_mm=0.25)[0]
    root, buck, ldo = dc["regulators"]
    assert ldo["input_current_a"] == pytest.approx(0.51)
    assert buck["input_voltage_v"] * buck["input_current_a"] * 0.88 == pytest.approx(
        buck["output_power_w"], abs=1e-8
    )
    assert root["output_power_w"] == pytest.approx(
        sum(r["loss_w"] for r in dc["regulators"])
        + dc["copper_loss_w"]
        + 0.5 * dc["loads"][0]["voltage_v"],
        abs=1e-8,
    )
    intent.regulators[1].input_range_v = [13, 16]
    assert (
        solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"][0]["status"]
        == "VRM_OUT_OF_REGULATION"
    )


def test_sense_boost_groups_negative_and_multiphase():
    board = make_board({"V": [("J", 0), ("U", 4), ("U", 10)], "GND": [("J", 0), ("U", 10)]})
    reg = Reg("J", "V", 1.2, sense_pins=["U.3"], ground_sense_pins=["U.2"])
    intent = PowerIntent(
        regulators=[reg],
        loads=[Load("U", "V", pin_groups=[PinGroup(["2"], 0.25), PinGroup(["3"], 0.75)])],
    )
    rows = solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"]
    assert rows[1]["voltage_v"] == pytest.approx(1.2, abs=1e-10)
    assert rows[0]["boost_mv"] > 0
    reg.voltage_v = -5
    reg.load_line_ohm = 0.01
    assert solve_power_tree(board, intent, dx_mm=0.25)[0]["loads"][1]["voltage_v"] == pytest.approx(
        -4.99
    )
    board = make_board({"V": [("J", 0), ("U", 5), ("L", 10)], "GND": [("J", 0), ("U", 5)]})
    intent = PowerIntent(
        regulators=[Reg("J", "V", 1.2, phases=[PhasePinSpec("J"), PhasePinSpec("L")])],
        loads=[Load("U", "V", 1)],
    )
    np.testing.assert_allclose(
        solve_power_tree(board, intent, dx_mm=0.25)[0]["regulators"][0]["phase_currents_a"],
        [0.5, 0.5],
        atol=1e-6,
    )


def test_diode_and_p1():
    board = make_board(
        {"V": [("J", 0), ("D", 5)], "V2": [("D", 5), ("U", 10)], "GND": [("J", 0), ("U", 10)]}
    )
    intent = PowerIntent(
        regulators=[Reg("J", "V", 5)],
        loads=[Load("U", "V2", 0.2)],
        series_links=[SeriesLinkIntent("D", "V", "V2", diode="junction")],
        models={"diodes": {"junction": {"is_a": 1e-10}}},
    )
    dc = solve_power_tree(board, intent, dx_mm=0.25)[0]
    assert 0.5 < dc["series"]["D"]["drop_v"] < 0.6
    pytest.importorskip("skfem")
    tri = solve_power_tree(board, intent, dx_mm=0.25, mesh_backend="tri_p1")[0]
    assert tri["loads"][0]["voltage_v"] == pytest.approx(dc["loads"][0]["voltage_v"], abs=0.003)


def test_clamps_and_airflow():
    heat = np.zeros((1, 4, 10))
    heat[0, 2, 5] = 1
    result = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        np.arange(10.0),
        np.arange(4.0),
        1,
        1,
        materials=ThermalMaterialProps(airflow_m_per_s=2, coating_top_m2k_per_w=0.001),
        edge_clamps=[ThermalEdgeClamp((0, 0), (0, 3), 0.5, 25)],
        joule_power_map_w=heat,
    )
    assert np.all(result.temperature_c[:, :, 0] == 25)
    assert result.clamp_heat_w[0] > 0.9
    assert result.heat_balance_error_w < 1e-8


def test_triangular_hole_and_bridge_variants():
    from eprjphys.solvers.pdn_network import IsolatedConverterSpec, SmpsSpec

    assert SmpsSpec("U", "V", 1, input_net="VIN").kind == "switcher"
    assert (
        IsolatedConverterSpec("U", "V", 1, input_net="VIN", output_ground_net="ISO").kind
        == "isolated"
    )
    pytest.importorskip("skfem")
    from shapely.geometry import box

    from eprjphys.core.ir import Via
    from eprjphys.solvers.fem_25d_tri import triangulate

    pts, k = triangulate(box(-2, -2, 2, 2), 0.4, [Via("V", 0, 0, 0.4, 0.8, "T", "B")])
    assert np.min(np.linalg.norm(pts, axis=1)) > 0.198
    assert np.max(abs(k @ np.ones(len(pts)))) < 1e-8


# ===========================================================================
# Source: test_offline_power_rules.py
# ===========================================================================


def _make_part(
    ref: str,
    value: str,
    pins: list[tuple[str, str]],
    *,
    kind: str = "power_converter",
    model: str = "",
    device: dict | None = None,
) -> Part:
    return Part(
        ref=ref,
        kind=kind,
        value=value,
        model=model or value,
        footprint="SOT-23-5",
        symbol=value,
        placement=None,
        pins=tuple(
            PinRecord(
                designator=ref,
                pin_number=str(i),
                pin_name=name,
                net=net,
                electrical_type="passive",
            )
            for i, (name, net) in enumerate(pins, 1)
        ),
        device=device or {},
    )


@pytest.mark.parametrize(
    ("chip", "expected_vfb", "expected_fsw", "expected_topo"),
    [
        ("TPS82130", 0.8, 2.0e6, "buck"),
        ("MP8759", 0.6, 700e3, "buck"),
        ("SC8701", 1.22, None, "buck_boost"),
        ("RY8310", 0.8, 1.4e6, "buck"),
        ("SY8088", 0.6, 1.5e6, "buck"),
        ("SY8089", 0.6, 1.0e6, "buck"),
        ("TPS54302", 0.596, 400e3, "buck"),
        ("TPS563201", 0.768, 580e3, "buck"),
        ("XL4015", 1.25, 180e3, "buck"),
        ("ETA3410", 0.6, 3.0e6, "buck"),
        ("JW5068", 0.6, 500e3, "buck"),
        ("SGM61230", 0.603, 410e3, "buck"),
        ("ME3116", 0.8, 550e3, "buck"),
        ("SM8103", 0.6, 500e3, "buck"),
        ("TMI3112H", 0.6, 2.3e6, "buck"),
        ("TLV62569", 0.6, 1.5e6, "buck"),
    ],
)
def test_chip_catalog_specs(chip, expected_vfb, expected_fsw, expected_topo):
    assert _CHIPS[chip] == (expected_vfb, expected_fsw, expected_topo)
    part = _make_part("U1", f"{chip}A", [("VIN", "12V"), ("GND", "GND")])
    _, freq = converter_defaults(part)
    assert freq == (expected_fsw or 500e3)


@pytest.mark.parametrize(
    ("desc", "expected_v"),
    [
        ("TP5108E23E-18", 1.8),
        ("TP5108E23E-28", 2.8),
        ("TPRT9013-12GB", 1.2),
        ("RT9013-33GB", 3.3),
        ("ME6211C33", 3.3),
        ("ME6211C28M5G-N", 2.8),
        ("ME6212C18M5G", 1.8),
        ("LP5907QMFX-3.3", 3.3),
        ("LP5907QMFX-3.3Q1", 3.3),
        ("XC6210B332MR", 3.3),
        ("SGM2019-3.3YN5G/TR", 3.3),
        ("SGM2036-1.8YN5G", 1.8),
        ("TLV75712PDBVR", 1.2),
        ("TLV75718PDBVR", 1.8),
        ("TLV75728PDBVR", 2.8),
        ("HE9073A33", 3.3),
        ("BL9198-33BAPRN", 3.3),
        ("AMS1117-3.3", 3.3),
        ("LM7805", 5.0),
    ],
)
def test_parse_fixed_ldo_voltage(desc, expected_v):
    assert parse_fixed_ldo_voltage(desc) == pytest.approx(expected_v)


@pytest.mark.parametrize(
    ("desc", "expected"),
    [
        ("B0505S-1WR3", (5.0, 5.0)),
        ("F0505S-1WR3", (5.0, 5.0)),
        ("F2403S-1WR3", (24.0, 3.3)),
        ("B1205S-2W", (12.0, 5.0)),
        ("B2412S", (24.0, 12.0)),
        ("AMS1117-3.3", None),
    ],
)
def test_parse_isolated_module_voltages(desc, expected):
    assert parse_isolated_module_voltages(desc) == expected


def test_voltage_field_rejects_adjustable_ranges():
    adj_part = _make_part(
        "U5",
        "MP8759GD-Z",
        [("VIN", "VDD_12V"), ("GND", "GND")],
        device={"output_voltage": "600mV~5.5V"},
    )
    assert voltage(adj_part, "output_voltage") is None

    adj_mod = _make_part(
        "U3",
        "TPS82130SILR",
        [("VIN", "+12V"), ("GND", "GND")],
        device={"output_voltage": "0.9V~6V"},
    )
    assert voltage(adj_mod, "output_voltage") is None

    fixed = _make_part(
        "U4",
        "LP5907QMFX-3.3Q1",
        [("VIN", "5V"), ("GND", "GND")],
        device={"output_voltage": "3.3V"},
    )
    assert voltage(fixed, "output_voltage") == pytest.approx(3.3)


def test_tps82130_integrated_buck_module_and_ams1117_tab_pins():
    # TPS82130 has an integrated inductor (no external SW pin) and adjustable output range field.
    u3 = _make_part(
        "U3",
        "TPS82130SILR",
        [("VIN", "+12V"), ("VOUT", "+1.8V"), ("FB", "FB_1V8"), ("GND", "GND")],
        device={"output_voltage": "0.9V~6V"},
    )
    r_top = _make_part("R1", "12k5", [("1", "+1.8V"), ("2", "FB_1V8")], kind="resistor")
    r_bot = _make_part("R2", "10k", [("1", "FB_1V8"), ("2", "GND")], kind="resistor")
    attached = {
        "+12V": [u3],
        "+1.8V": [u3, r_top],
        "FB_1V8": [u3, r_top, r_bot],
        "GND": [u3, r_bot],
    }
    stage = identify_converter(u3, attached, {"GND"})
    assert stage is not None
    assert stage.kind == "buck"
    vout, conf, note = output_voltage(u3, stage, attached)
    assert vout == pytest.approx(1.8)
    assert conf == "high"
    assert "TPS82130" in note

    # AMS1117-3.3 with ADJ(GND) and VOUT(TAB) pin names.
    u9 = _make_part(
        "U9",
        "AMS1117-3.3",
        [("ADJ(GND)", "GND"), ("VOUT(TAB)", "V3.3"), ("VIN", "5V")],
    )
    stage9 = identify_converter(u9, {"GND": [u9], "V3.3": [u9], "5V": [u9]}, {"GND"})
    assert stage9 is not None
    assert stage9.kind == "ldo"
    assert stage9.src == "5V" and stage9.dst == "V3.3"
    v9, conf9, _ = output_voltage(u9, stage9, {"GND": [u9], "V3.3": [u9], "5V": [u9]})
    assert v9 == pytest.approx(3.3)
    assert conf9 == "medium"


@pytest.mark.parametrize(
    "part_name",
    ["MT9700-N", "SY6280AAC", "LPW5209AB5F", "TPS2553DBVR", "SGM2551A", "SGM2590D", "LM66100DCKR"],
)
def test_power_switch_identified_not_ldo(part_name):
    sw = _make_part(
        "U10",
        part_name,
        [("VIN", "VCC5V0_SYS"), ("VOUT", "USB_VBUS0"), ("GND", "GND"), ("EN", "EN_USB")],
    )
    assert is_power_switch_part(sw)
    attached = {"VCC5V0_SYS": [sw], "USB_VBUS0": [sw], "GND": [sw], "EN_USB": [sw]}
    stage = identify_converter(sw, attached, {"GND"})
    assert stage is not None
    assert stage.kind == "power_switch"
    assert stage.src == "VCC5V0_SYS" and stage.dst == "USB_VBUS0"


def test_isolated_module_f2403s_voltage_derivation():
    iso = _make_part(
        "U3",
        "F2403S-1WR3",
        [("+VIN", "24V_IN"), ("-VIN", "GND"), ("+VO", "ISO_RAIL"), ("-VO", "GND_ISO")],
    )
    attached = {"24V_IN": [iso], "GND": [iso], "ISO_RAIL": [iso], "GND_ISO": [iso]}
    stage = identify_converter(iso, attached, {"GND", "GND_ISO"})
    assert stage is not None
    assert stage.kind == "isolated"
    vout, conf, why = output_voltage(iso, stage, attached)
    assert vout == pytest.approx(3.3)
    assert conf == "medium"
    assert "24V -> 3.3V" in why


def test_power_switch_and_external_source_end_to_end():
    """USB -> MT9700 power switch -> USB_VBUS -> ESP32; generic wafer header ignored."""
    board = BoardGeometry("pwr_sw", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    rows = {"+5V": 0, "USB_VBUS": 1, "SIG_W": 2, "GND": 3}

    def add(ref, x, value, contacts, **attrs):
        pins = {str(i): name for i, (_, name) in enumerate(contacts, 1)}
        board.components.append(
            Component(ref, ref, "Top", x, 1, value=value, attributes=attrs, pin_functions=pins)
        )
        for i, (net, _) in enumerate(contacts, 1):
            board.pads.append(Pad(ref, str(i), net, "Top", x, rows[net], 0.45, 0.45))

    add("USB1", 1, "Type-C", [("+5V", "VBUS"), ("GND", "GND")])
    add("U1", 3, "MT9700-N", [("+5V", "VIN"), ("USB_VBUS", "VOUT"), ("GND", "GND")])
    add("U2", 5, "ESP32-S3", [("USB_VBUS", "VDD"), ("GND", "GND")])
    # Generic 2-pin header on a non-power net should NOT be promoted to an external source.
    add("J2", 7, "WAFER-GH1.25-2P", [("SIG_W", "1"), ("GND", "2")])
    for net, y in rows.items():
        board.traces.append(TraceSegment(net, "Top", (0, y), (10, y), 0.4))

    fused = fuse_parts(ProjectPinNetlist(project_name="pwr_sw", source_kind="test"), board)
    draft = infer_power(board, fused)
    # External source has explicit kind="source"; J2 is excluded.
    assert [(r["refdes"], r["kind"], r["output_net"]) for r in draft.regulators] == [
        ("USB1", "source", "+5V")
    ]
    # MT9700 is modeled as a pass-through series_link with Vout = Vin = 5.0V.
    assert [lnk["refdes"] for lnk in draft.series_links] == ["U1"]
    assert draft.series_links[0]["resistance_ohm"] == pytest.approx(0.08)
    rails = {r["net"]: r["nominal_voltage_v"] for r in draft.rails}
    assert rails["+5V"] == pytest.approx(5.0)
    assert rails["USB_VBUS"] == pytest.approx(5.0)
    # ESP32 load uses Wi-Fi/BLE RF prior (0.12 A), folded upstream through U1 onto +5V.
    assert draft.loads[0]["current_a"] == pytest.approx(0.12)
    assert draft.analysis["inference"]["load_flow_a"]["+5V"]["U1"] == pytest.approx(0.12)
    # Full intent schema validation passes cleanly.
    intent = draft_power_intent_from_board(board)
    assert intent.regulators[0].kind == "source"
    assert intent.series_links[0].refdes == "U1"


@pytest.mark.parametrize(
    ("value", "net", "kind", "expected_a", "expected_conf", "expected_tag"),
    [
        ("RK3588", "VDD_CPU_BIG0", "mcu_soc", 0.5, "low", "SoC/AP core prior"),
        ("XC7Z030", "VCCAUX_1V8", "mcu_soc", 0.35, "low", "SoC/FPGA logic prior"),
        ("MT53E1G32D2FW-LPDDR4", "VDD2_DDR", "transceiver_ic", 0.25, "low", "DDR memory prior"),
        ("ESP32-S3-WROOM", "3V3", "mcu_soc", 0.12, "low", "Wi-Fi/BLE RF prior"),
        ("CH592F", "3V3", "mcu_soc", 0.12, "low", "Wi-Fi/BLE RF prior"),
        ("RTL8211F", "3V3_PHY", "transceiver_ic", 0.135, "high", "RTL8211F"),
        ("ES8388", "AUD_3V3", "transceiver_ic", 0.06, "low", "audio codec/amp prior"),
        ("STM32F407VGT6", "3V3", "mcu_soc", 0.059, "high", "STM32F407"),
        ("CH340C", "3V3", "transceiver_ic", 0.012, "high", "CH340"),
        ("W25Q128JV", "3V3", "transceiver_ic", 0.015, "high", "W25Q"),
        ("INA226AIDGSR", "3V3", "transceiver_ic", 0.005, "low", "logic/analog/sensor prior"),
        ("GS8558-SR", "3V3", "transceiver_ic", 0.005, "low", "logic/analog/sensor prior"),
    ],
)
def test_refined_load_current_priors(value, net, kind, expected_a, expected_conf, expected_tag):
    part = _make_part("U1", value, [("VDD", net), ("GND", "GND")], kind=kind)
    row, conf, note = _load(part, net, "GND", 1)
    assert row["current_a"] == pytest.approx(expected_a)
    assert conf == expected_conf
    assert expected_tag in note
    if expected_conf == "low":
        assert "power-intent.yaml" in note


def test_generic_header_without_power_attrs_not_promoted():
    header = _make_part(
        "U5",
        "WAFER-GH1.25-5PWB",
        [("1", "W"), ("2", "GND")],
        kind="connector",
    )
    assert _source(header, "W", entry=True) is None
