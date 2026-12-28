"""Port reduction, Bernoulli envelopes and bidirectional PDN regression coupons."""

from dataclasses import replace

import numpy as np
import pytest

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, TraceSegment, Via
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers import (
    LdoSpec,
    RailSolveSpec,
    ResistiveBridgeSpec,
    ThermalMaterialProps,
    dc_ir_core,
    solve_multirail_pdn,
)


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
