"""Compare fixed-grid edits with independently remeshed, freshly factored boards."""

import base64
from dataclasses import replace

import numpy as np
import pytest

from eprjphys.core.ir import BoardGeometry, CopperPolygon, NetInfo, StackupLayer, Via
from eprjphys.solvers import (
    BoardDiscretization,
    CachedDCIRModel,
    DcViaStudy,
    RebuildRequiredError,
    ReturnStudy,
    TerminalSpec,
    ViaSpec,
)
from eprjphys.solvers.dc_types import ContactCalibration
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    solve_gnd_return_noise_scan,
)


def board_case() -> BoardGeometry:
    return BoardGeometry(
        name="barrel_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon("GND", layer, ((0, 0), (16, 0), (16, 8), (0, 8), (0, 0)))
            for layer in ("Top", "Bot")
        ],
        vias=[Via("GND", 3.5, 2.5, 0.3, 0.6, "Top", "Bot")],
    )


def dc_model(board, space):
    return CachedDCIRModel.from_board(
        board,
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=3.3)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        discretization=space,
    )


def scan_config() -> GndReturnScanConfig:
    return GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=1,
        reference_point=("Top", 1.5, 3.5),
        n_points=5,
        aggressors=[NoiseAggressorSpec("a", "a", "custom", "Bot", 14.5, 3.5, associated_net="CLK")],
        victims=[NoiseVictimSpec("b", "b", "custom", "Top", 12.5, 3.5)],
        decaps=[DecapElement("C1", "VCC", "GND", "Bot", 13.5, 3.5, 1e-7, 0.6e-9, 0.01)],
    )


def test_shared_graph_is_reused_and_stale_board_is_rejected(monkeypatch):
    board = board_case()
    grid = BoardDiscretization(board, 1.0)
    model = dc_model(board, grid)
    assert model.mesh is grid.copper("GND")
    assert not model.mesh.cell_id.flags.writeable
    result = model.solve_with_temperature()
    monkeypatch.setattr(type(model.mesh), "from_specs", lambda *a, **k: pytest.fail("remeshed"))
    scan = solve_gnd_return_noise_scan(board, scan_config(), discretization=grid)
    assert scan.summary["stitching_via_count"] == 1
    assert scan.summary["z_dc_self_mohm"] == pytest.approx(result.max_ir_drop_v * 1e3, abs=0.00051)
    from eprjphys.solvers import solve_coupled_electro_thermal_from_board

    coupled = solve_coupled_electro_thermal_from_board(
        board,
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=0.0)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        discretization=grid,
    )
    assert coupled.thermal_result.temperature_c.shape == model.mesh.copper_mask.shape
    board.vias.clear()
    with pytest.raises(ValueError, match="changed"):
        dc_model(board, grid)


def test_dc_preview_nonzero_boundary_and_multiple_barrels_match_full_solve(monkeypatch):
    board = board_case()
    model = dc_model(board, BoardDiscretization(board, 1.0))
    study = DcViaStudy(model, "GND")
    # One touches a fixed source. The other distributes its barrel over four contacts.
    candidates = [
        ViaSpec(x, y, 0.3, "Top", "Bot", pad_mm=0.6, net="GND") for x, y in [(1.5, 3.5), (11, 4)]
    ]
    updated = replace(
        board,
        vias=board.vias
        + [Via("GND", v.x_mm, v.y_mm, v.drill_mm, v.pad_mm, "Top", "Bot") for v in candidates],
    )
    full = dc_model(updated, BoardDiscretization(updated, 1.0)).solve_with_temperature()
    monkeypatch.setattr("eprjphys.solvers.field_operator.splu", lambda *a: pytest.fail("refactor"))
    change = study.preview(candidates)
    assert change.updated_drop_mv == pytest.approx(full.max_ir_drop_v * 1e3, rel=1e-8)
    assert change.updated_sink_avg_mv == pytest.approx(full.sink_avg_ir_drop_v * 1e3, rel=1e-8)
    assert change.updated_loss_w == pytest.approx(full.joule_power_w, rel=1e-8)
    assert change.added_via_peak_a == pytest.approx(
        [v.abs_current_a for v in full.via_currents[1:]]
    )
    assert change.existing_via_peak_a[0][2] == pytest.approx(full.via_currents[0].abs_current_a)
    assert change.saved_mv > 0 and change.residual < 1e-9
    assert study.preview([]).saved_mv == 0
    assert study.preview(candidates) == change
    with pytest.raises(RebuildRequiredError):
        study.preview([replace(candidates[0], x_mm=100)])


@pytest.mark.parametrize("radius", [0.1, 0.45])
def test_dc_preview_keeps_terminal_projection_and_contact_work(radius, monkeypatch):
    board = board_case()
    case = dc_model(board, BoardDiscretization(board, 0.5))
    calibration = ContactCalibration(vias=False, port_radius_mm=radius, strict=True)
    base = case.solve_with_temperature(60, contact_calibration=calibration)
    study = DcViaStudy(case, "GND", 60, port_radius_mm=radius)
    candidate = ViaSpec(11, 4, 0.3, "Top", "Bot", pad_mm=0.6, net="GND", plating_m=25e-6)
    via = Via("GND", 11, 4, 0.3, 0.6, "Top", "Bot", plating_m=25e-6)
    updated = replace(board, vias=[*board.vias, via])
    full = dc_model(updated, BoardDiscretization(updated, 0.5)).solve_with_temperature(
        60, contact_calibration=calibration
    )
    monkeypatch.setattr("eprjphys.solvers.field_operator.splu", lambda *a: pytest.fail("refactor"))
    trial = study.preview([candidate])
    assert trial.baseline_drop_mv == pytest.approx(base.max_ir_drop_v * 1e3, rel=1e-8)
    assert trial.baseline_sink_avg_mv == pytest.approx(base.sink_avg_ir_drop_v * 1e3, rel=1e-8)
    assert trial.updated_drop_mv == pytest.approx(full.max_ir_drop_v * 1e3, rel=1e-8)
    assert trial.updated_sink_avg_mv == pytest.approx(full.sink_avg_ir_drop_v * 1e3, rel=1e-8)
    assert trial.updated_loss_w == pytest.approx(full.joule_power_w, rel=1e-8)
    assert trial.added_via_peak_a[0] == pytest.approx(full.via_currents[-1].abs_current_a)
    assert trial.residual < 1e-9
    assert study.preview([]).saved_mv == 0
    with pytest.raises(RebuildRequiredError, match="projection"):
        study.preview(copper_cells=[object()])


@pytest.mark.parametrize("farads", [0, 22e-9])
def test_complex_cap_and_via_response_matches_full_solve(farads):
    board, cfg = board_case(), scan_config()
    grid = BoardDiscretization(board, 1.0)
    cfg.aggressors.append(NoiseAggressorSpec("a2", "a2", "custom", "Top", 10.5, 4.5))
    study = ReturnStudy(board, 17e6, cfg, discretization=grid)
    via = ViaSpec(11, 4, 0.3, "Top", "Bot", pad_mm=0.6, net="GND")
    trial = study.preview(capacitance_f={"C1": farads}, vias=[via])
    updated = replace(board, vias=board.vias + [Via("GND", 11, 4, 0.3, 0.6, "Top", "Bot")])
    caps = [replace(cfg.decaps[0], capacitance_f=farads)] if farads else []
    ref = ReturnStudy(
        updated, 17e6, replace(cfg, decaps=caps), discretization=BoardDiscretization(updated, 1.0)
    ).preview()
    np.testing.assert_allclose(trial.updated_loop_ohm, ref.baseline_loop_ohm, rtol=1e-8)
    np.testing.assert_allclose(trial.updated_transfer_ohm, ref.baseline_transfer_ohm, rtol=1e-8)
    assert trial.residual < 1e-10
    with pytest.raises(RebuildRequiredError):
        study.preview(capacitance_f={"absent": 1e-8})


def test_floating_return_reports_no_dc_instead_of_a_synthetic_via():
    board = board_case()
    board.vias.clear()
    cfg = scan_config()
    result = solve_gnd_return_noise_scan(board, cfg)
    assert result.summary["z_dc_self_mohm"] is None
    assert result.summary["floating_aggressors"] == ["a"]
    no_return = solve_gnd_return_noise_scan(
        board, replace(cfg, include_plane_capacitance=False, include_decaps=False)
    )
    assert not no_return.summary["balance_passed"]
    assert no_return.summary["z_peak_self_mohm"] is None
    assert no_return.summary["gnd_impedance_peak_mhz"] is None
    assert no_return.summary["gnd_peak_resonance_mhz"] is None
    assert no_return.markers["impedance_peak_index"] is None
    assert no_return.markers["antiresonance_index"] is None
    assert no_return.field_snapshots["diagnostic_only"]
    assert not no_return.coupling_matrix
    assert {item["rule_code"] for item in no_return.findings} == {
        "GND_FLOATING_PORT",
        "GND_NUMERICAL_BALANCE",
    }
    assert result.summary["stitching_via_count"] == 0
    with pytest.raises(RebuildRequiredError, match="floating"):
        ReturnStudy(board, 1e6, cfg)


def test_two_grid_indicators_and_independent_analytical_target():
    from shapely.geometry import LineString

    from eprjphys.solvers import compare_field_reference, copper_resistivity, verify_dc_grid
    from eprjphys.solvers.benchmark_reference import ReferenceCase, ReferenceMetric

    board = board_case()
    board.vias.clear()
    board.stackup = board.stackup[:1]
    board.polygons = board.polygons[:1]
    sources = [TerminalSpec("src", "Top", LineString([(0, 0), (0, 8)]), voltage_v=3.3)]
    sinks = [TerminalSpec("load", "Top", LineString([(16, 0), (16, 8)]), current_a=1)]
    # Fine mesh has 64 cells and 63 intervals between terminal centres.
    expected = 1e3 * copper_resistivity(25) * (16 - 0.25) / (8 * 35e-6)
    target = ReferenceMetric("max_ir_drop_mv", expected, "mV")
    case = ReferenceCase("strip", "dc_ir", "analytical", (target,))
    audit = verify_dc_grid(board, "GND", sources, sinks, dx_mm=0.5, reference=case)
    assert audit.drop_stable and audit.reference.passed
    assert audit.fine.balance.passed and audit.coarse.balance.passed
    assert audit.fine.max_ir_drop_v * 1e3 == pytest.approx(expected, rel=1e-7)
    assert audit.change["max_ir_drop_mv"] > 0
    strict = verify_dc_grid(board, "GND", sources, sinks, dx_mm=0.5, relative_tolerance=0.001)
    assert not strict.drop_stable
    assert strict.stable["peak_current_density_a_per_mm2"]
    limited = verify_dc_grid(board, "GND", sources, sinks, dx_mm=0.5, max_grid_cells=520)
    assert not limited.drop_stable and limited.issues == ("fine_grid_budget",)
    with pytest.raises(ValueError, match="requires mV"):
        compare_field_reference(replace(case, metrics=(replace(target, unit="V"),)), dc=audit.fine)
    assert not compare_field_reference(case).passed


def test_thermal_energy_and_solved_barrel_loss_are_independent_of_ipc_rating():
    from eprjphys.solvers import check_via_currents, solve_coupled_electro_thermal_from_board

    board = board_case()
    coupled = solve_coupled_electro_thermal_from_board(
        board,
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=0.0)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.2)],
        dx_mm=1,
        dy_mm=1,
    )
    th = coupled.thermal_result
    assert th.boundary_converged
    assert th.ambient_heat_w == pytest.approx(th.total_power_w, rel=1e-6)
    assert th.heat_balance_error_w < 1e-8
    result = dc_model(board, BoardDiscretization(board, 1)).solve_with_temperature()
    via = result.via_currents[0]
    assert via.connected and result.balance.passed
    report = check_via_currents([via])
    assert report.assessments[0].field_loss_w == via.joule_power_w


def test_shared_pdn_graph_reuses_ground_and_computes_component_margin(monkeypatch):
    from eprjphys.core.ir import Pad
    from eprjphys.solvers import RailSolveSpec, solve_multirail_pdn

    board = board_case()
    board.vias.clear()
    board.polygons[0] = replace(board.polygons[0], net="VCC")
    for ref, x in (("J1", 1.5), ("U1", 14.5)):
        board.pads.extend(
            [
                Pad(ref, "1", "VCC", "Top", x, 3.5, 0.6, 0.6),
                Pad(ref, "2", "GND", "Bot", x, 3.5, 0.6, 0.6),
            ]
        )
    grid = BoardDiscretization(board, 1.0)
    power, ground = grid.copper("VCC"), grid.copper("GND")
    monkeypatch.setattr(type(power), "from_specs", lambda *a, **k: pytest.fail("remeshed"))
    rail = RailSolveSpec("VCC", 3.3, 1.0, ("J1",), ("U1",), max_ir_drop_mv=5)
    result = solve_multirail_pdn(board, [rail], discretization=grid)
    solved = result.rail_results[0]
    assert solved.gnd_result.copper_mask is ground.copper_mask
    assert solved.component_loop_margin_mv["U1"] == pytest.approx(5 - solved.loop_ir_drop_v * 1e3)
    assert result.thermal_result.total_power_w == pytest.approx(result.total_joule_power_w)


def test_local_refinement_reports_sensitive_quantities():
    from eprjphys.solvers import solve_roi_refined_ir

    board = board_case()
    result = solve_roi_refined_ir(
        board,
        "GND",
        sources=[TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=0.0)],
        sinks=[TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        dx_coarse_mm=1.0,
        dy_coarse_mm=1.0,
        dx_fine_mm=0.25,
        rois=[(0, 0, 8, 8)],
    )
    assert result.rois
    sub = result.rois[0]
    assert replace(sub, fine_peak_j_a_per_mm2=sub.coarse_peak_j_a_per_mm2 + 100).to_summary_dict()[
        "refine_again"
    ]
    assert not result.unresolved_indices


def test_many_barrel_contacts_reuse_lu_without_a_dense_response(monkeypatch):
    board = board_case()
    h = 0.125
    model = dc_model(board, BoardDiscretization(board, h))
    study = DcViaStudy(model, "GND")
    vias = [ViaSpec(x, 4, 0.3, "Top", "Bot", pad_mm=0.6, net="GND") for x in (7, 9, 11, 13)]
    updated = replace(
        board,
        vias=board.vias
        + [Via("GND", v.x_mm, v.y_mm, v.drill_mm, v.pad_mm, "Top", "Bot") for v in vias],
    )
    expected = dc_model(updated, BoardDiscretization(updated, h)).solve_with_temperature()
    monkeypatch.setattr("eprjphys.solvers.field_operator.splu", lambda *a: pytest.fail("refactor"))
    result = study.preview(vias)
    assert result.updated_drop_mv == pytest.approx(expected.max_ir_drop_v * 1e3, rel=1e-7)
    assert result.updated_loss_w == pytest.approx(expected.joule_power_w, rel=1e-7)
    assert result.residual < 1e-9


def test_stitching_candidate_requires_matching_signal_and_reports_signed_gain():
    from eprjphys.solvers import BoardReturnPathCrossing, ReturnPathIssueKind

    crossing = BoardReturnPathCrossing(
        net="CLK",
        layer="Top",
        ref_layer="Bot",
        kind=ReturnPathIssueKind.SPLIT_CROSSING,
        start_mm=(9, 4),
        end_mm=(10, 4),
        length_mm=1,
        trace_width_mm=0.2,
        severity_score=0.8,
        suggested_stitching_via_mm=(11, 4),
    )
    study = ReturnStudy(board_case(), 17e6, scan_config())
    result = study.evaluate_crossing(crossing, "Top", "Bot")
    assert result.aggressor_ids == ("a",) and result.victim_ids == ("b",)
    assert result.saved_loop_mohm.shape == (1,)
    assert np.isfinite(result.updated_transfer_ohm).all()
    with pytest.raises(RebuildRequiredError, match="aggressor"):
        study.evaluate_crossing(replace(crossing, net="other"), "Top", "Bot")


def test_mixed_voltage_boundary_and_clipped_via_do_not_fake_a_connection():
    from eprjphys.solvers import CopperMesh, LayerCopperSpec

    layers = [
        LayerCopperSpec(layer, 35e-6, copper_mask=np.ones((2, 5), dtype=bool))
        for layer in ("Top", "Bot")
    ]
    mesh = CopperMesh.from_specs(
        layers,
        [ViaSpec(-4.0, 0.2, 0.3, "Top", "Bot")],
        dx_mm=1,
        dy_mm=1,
    )
    assert mesh.n_comp == 2 and not len(mesh.u_via)
    terms = [
        TerminalSpec(str(x), "Top", (x, 0.5), voltage_v=v) for x, v in [(0.5, 3.3), (4.5, 3.299)]
    ]
    load = [TerminalSpec("load", "Top", (2.5, 0.5), current_a=0.5)]
    solved = CachedDCIRModel.from_mesh(mesh, terms, load).solve_with_temperature()
    assert solved.balance.passed
    with pytest.raises(ValueError, match="Conflicting"):
        CachedDCIRModel.from_mesh(mesh, [terms[0], replace(terms[0], voltage_v=1)], load)


def test_return_study_full_band_sweep_reuses_fixed_pattern_and_factorizations(monkeypatch):
    board = board_case()
    grid = BoardDiscretization(board, 0.5)
    cfg = replace(scan_config(), n_points=9, include_dc=True, dx_mm=0.5)
    study = ReturnStudy.for_sweep(board, cfg, discretization=grid)
    assert len(study.frequencies_hz) >= 9
    assert study.frequencies_hz[0] == 0.0
    assert study._ac_pattern is not None
    assert study._dc_pattern is not None

    # After construction, full-band preview_sweep must NOT call splu or rebuild patterns.
    monkeypatch.setattr(
        "eprjphys.solvers.field_operator.splu", lambda *a, **kw: pytest.fail("refactor")
    )
    via = ViaSpec(9.5, 4.0, 0.3, "Top", "Bot", pad_mm=0.6, net="GND")
    sweep_cap = study.preview_sweep(capacitance_f={"C1": 22e-9}, vias=[via])
    assert sweep_cap.frequencies_hz == study.frequencies_hz
    assert sweep_cap.updated_loop_ohm.shape == (len(study.frequencies_hz), 1)
    assert sweep_cap.updated_transfer_ohm.shape == (len(study.frequencies_hz), 1, 1)
    assert sweep_cap.max_residual < 1e-9

    # Verify second cap sweep reuses Woodbury response columns without error and stays accurate.
    sweep_open = study.preview_sweep(capacitance_f={"C1": 0.0}, vias=[via])
    assert sweep_open.max_residual < 1e-9

    # Cross-check against fresh rebuilt models at DC (0 Hz) and two AC frequencies.
    monkeypatch.undo()
    rebuilt_board = replace(
        board,
        vias=board.vias + [Via("GND", via.x_mm, via.y_mm, via.drill_mm, via.pad_mm, "Top", "Bot")],
    )
    rebuilt_cfg = replace(
        cfg,
        decaps=[replace(cfg.decaps[0], capacitance_f=22e-9)],
    )
    for idx in (0, len(study.frequencies_hz) // 2, len(study.frequencies_hz) - 1):
        freq = study.frequencies_hz[idx]
        if freq == 0.0:
            # At DC, capacitors are open; updated loop matches pure DC via addition.
            ref_dc = ReturnStudy(
                rebuilt_board,
                [0.0],
                rebuilt_cfg,
                discretization=BoardDiscretization(rebuilt_board, 0.5),
            ).preview()
            np.testing.assert_allclose(
                sweep_cap.updated_loop_ohm[idx], ref_dc.baseline_loop_ohm, rtol=1e-7
            )
        else:
            ref = ReturnStudy(
                rebuilt_board,
                freq,
                rebuilt_cfg,
                discretization=BoardDiscretization(rebuilt_board, 0.5),
            )
            ref_p = ref.preview()
            np.testing.assert_allclose(
                sweep_cap.updated_loop_ohm[idx], ref_p.baseline_loop_ohm, rtol=1e-7
            )
            np.testing.assert_allclose(
                sweep_cap.updated_transfer_ohm[idx], ref_p.baseline_transfer_ohm, rtol=1e-7
            )


def test_return_preview_series_edits_match_rebuilt_capacitor_without_changing_baseline():
    from eprjphys.server.bridge.cache import CachedBoardEntry
    from eprjphys.server.bridge.common import BridgeValidationError
    from eprjphys.server.bridge.studies import _preview_return

    board, cfg = board_case(), scan_config()
    entry = CachedBoardEntry("test", "board", board, None)
    freqs = [0.0, 3.5e6, 17e6, 100e6]
    request = dict(
        dx_mm=cfg.dx_mm,
        gnd_net="GND",
        frequencies_hz=freqs,
        reference_point=dict(layer="Top", x_mm=1.5, y_mm=3.5),
        aggressors=[cfg.aggressors[0].to_dict()],
        victims=[cfg.victims[0].to_dict()],
        decaps=[cfg.decaps[0].to_dict()],
    )
    original = _preview_return(entry, request)
    assert original["ok"] and original["candidate_count"] == 0
    for changes, expected in [
        (dict(esr_mohm={"C1": 150.0}), dict(esr_ohm=0.15)),
        (dict(esl_nh={"C1": 2.5}), dict(esl_h=2.5e-9)),
        (
            dict(capacitance_nf={"C1": 22}, esr_mohm={"C1": 80}, esl_nh={"C1": 1.5}),
            dict(capacitance_f=22e-9, esr_ohm=0.08, esl_h=1.5e-9),
        ),
    ]:
        result = _preview_return(entry, {**request, **changes})
        assert result["ok"] and result["study_cache_hit"] and result["candidate_count"] == 1
        assert result["max_residual"] < 1e-8
        assert result["input_sources"]["decap_overrides"] == "explicit"
        assert result["trial_conditions"]["decap_overrides"]["C1"] == pytest.approx(expected)
        assert result["baseline_loop_mohm"] == original["baseline_loop_mohm"]
        assert result["updated_loop_mohm"] != result["baseline_loop_mohm"]
        rebuilt = replace(cfg, decaps=[replace(cfg.decaps[0], **expected)])
        direct = ReturnStudy(board, freqs, rebuilt).preview_sweep()
        np.testing.assert_allclose(
            result["updated_loop_mohm"], abs(direct.baseline_loop_ohm[:, 0]) * 1e3, atol=5e-5
        )
    reset = _preview_return(entry, request)
    assert reset["updated_loop_mohm"] == original["baseline_loop_mohm"]
    single = {**request, "frequency_hz": freqs[-1], "esl_nh": {"C1": 2.5}}
    del single["frequencies_hz"]
    result = _preview_return(entry, single)
    assert result["ok"] and result["updated_loop_mohm"] != result["baseline_loop_mohm"]
    missing = _preview_return(entry, {**request, "esr_mohm": {"C2": 45}})
    assert not missing["ok"] and missing["rebuild_required"] and "C2" in missing["error"]
    for bad in (
        {"esr_mohm": {"C1": -5}},
        {"esl_nh": {"C1": float("nan")}},
        {"capacitance_nf": {"C1": 22}, "capacitance_f": {"C1": 0}},
    ):
        with pytest.raises(BridgeValidationError):
            _preview_return(entry, {**request, **bad})


def test_return_preview_accepts_adaptive_scan_points_beyond_base_grid_limit():
    from eprjphys.server.bridge.cache import CachedBoardEntry
    from eprjphys.server.bridge.common import BridgeValidationError
    from eprjphys.server.bridge.studies import _preview_return

    board, cfg = board_case(), replace(scan_config(), n_points=81, max_refinement_points=2)
    scan = solve_gnd_return_noise_scan(board, cfg)
    assert len(scan.frequencies_hz) > cfg.n_points
    entry = CachedBoardEntry("test", "board", board, None)
    request = dict(
        dx_mm=cfg.dx_mm,
        gnd_net="GND",
        n_points=cfg.n_points,
        max_refinement_points=cfg.max_refinement_points,
        frequencies_hz=scan.frequencies_hz,
        reference_point=scan.reference_anchor,
        aggressors=[cfg.aggressors[0].to_dict()],
        victims=[cfg.victims[0].to_dict()],
        decaps=[cfg.decaps[0].to_dict()],
        capacitance_nf={"C1": 22},
    )
    preview = _preview_return(entry, request)
    assert preview["ok"] and preview["frequencies_hz"] == scan.frequencies_hz
    assert preview["max_residual"] < 1e-8
    with pytest.raises(BridgeValidationError, match="at most"):
        _preview_return(entry, {**request, "frequencies_hz": list(range(90))})


def test_native_return_fields_and_paired_preview_match_refactored_solution():
    def unpack(frame, layer):
        return np.frombuffer(base64.b64decode(frame["layers"][layer]), "<f4").reshape(-1, 5)

    board, cfg = board_case(), scan_config()
    cfg.aggressors[0].trace_path_mm = [(14.5, 3.5), (2.5, 3.5)]
    result = solve_gnd_return_noise_scan(board, cfg)
    fs = result.field_snapshots
    assert len(fs["frames"]) == len(result.frequencies_hz)
    assert fs["grid"]["channels"] == ["v_mv", "jx_re", "jx_im", "jy_re", "jy_im"]
    dc = unpack(fs["frames"][0], "Bot")
    ac = unpack(fs["frames"][-1], "Bot")
    assert len(dc) == len(fs["grid"]["cells"]["Bot"])
    assert np.all(dc[:, [2, 4]] == 0)
    assert np.any(np.abs(ac[:, [2, 4]]) > 1e-6)
    key = fs["snapshots"][str(len(result.frequencies_hz) - 1)]["layers"]["Bot"]
    np.testing.assert_allclose(
        np.linalg.norm(ac[:, 1:], axis=1),
        np.asarray(key["j_a_mm2"], dtype=float).ravel()[fs["grid"]["cells"]["Bot"]],
        atol=5.1e-5,
        rtol=1e-6,
    )

    via = ViaSpec(9.5, 4.0, 0.3, "Top", "Bot", pad_mm=0.6, net="GND")
    freqs = [0.0, result.frequencies_hz[-1]]
    trial = ReturnStudy.for_sweep(board, cfg, frequencies_hz=freqs).preview_sweep(
        vias=[via], capacitance_f={"C1": 22e-9}, include_fields=True
    )
    pair = trial.field_snapshots
    assert pair["grid"]["cells"] == fs["grid"]["cells"]
    segments = pair["grid"]["via_segments"]
    assert len(segments) == 2 and segments[-1]["candidate"]
    before = np.frombuffer(base64.b64decode(pair["before"][0]["via_a"]), "<c8")
    after = np.frombuffer(base64.b64decode(pair["after"][0]["via_a"]), "<c8")
    # 1 A injected on Bot, 0 V reference on Top. Both segments are oriented Top -> Bot.
    np.testing.assert_allclose(before, [-1, 0], atol=1e-6)
    assert -1 < after[1].real < 0 and sum(after) == pytest.approx(-1, abs=1e-6)
    updated = replace(board, vias=board.vias + [Via("GND", 9.5, 4.0, 0.3, 0.6, "Top", "Bot")])
    rebuilt = solve_gnd_return_noise_scan(
        updated, replace(cfg, decaps=[replace(cfg.decaps[0], capacitance_f=22e-9)])
    )
    for i in (0, -1):
        for layer in ("Top", "Bot"):
            np.testing.assert_allclose(
                unpack(pair["before"][i], layer),
                unpack(fs["frames"][i], layer),
                rtol=2e-5,
                atol=2e-6,
            )
            np.testing.assert_allclose(
                unpack(pair["after"][i], layer),
                unpack(rebuilt.field_snapshots["frames"][i], layer),
                rtol=2e-5,
                atol=2e-6,
            )


def test_return_preview_accepts_eleven_sites_from_native_grid():
    from eprjphys.core.ir import BoardOutline
    from eprjphys.server.bridge.studies import _parse_study_via_specs

    board = board_case()
    board.outline = BoardOutline(board.polygons[0].exterior_mm)
    cfg = scan_config()
    fields = solve_gnd_return_noise_scan(board, cfg).field_snapshots
    grid = fields["grid"]
    ox, oy = grid["origin_mm"]
    trial = fields["trial_vias"]
    # Fresh and JSON-restored trial meshes expose the same nested lists.
    assert trial["outline_mm"] == {
        "exterior": [list(point) for point in board.outline.exterior_mm],
        "cutouts": [],
    }
    candidates = [
        {
            "x_mm": ox + (idx % grid["nx"] + 0.5) * grid["dx_mm"],
            "y_mm": oy + (idx // grid["nx"] + 0.5) * grid["dy_mm"],
            "drill_mm": 0.3,
            "pad_mm": 0.5,
        }
        for idx, cu, free, edge in trial["sites"]
        if cu >= 250 and free >= 400 and edge >= 500
    ][:11]
    vias = _parse_study_via_specs(candidates, board=board, default_net="GND")
    assert len(vias) == 11
    sweep = ReturnStudy.for_sweep(board, cfg, frequencies_hz=[0, 1e6]).preview_sweep(
        vias=vias, include_fields=True
    )
    fields = sweep.field_snapshots
    assert sum(s["candidate"] for s in fields["grid"]["via_segments"]) == 11
    assert len(fields["before"]) == len(fields["after"]) == 2
    assert fields["before"][1]["layers"]["Bot"] != fields["after"][1]["layers"]["Bot"]


def test_trial_sites_exclude_internal_obstacles_and_require_both_contacts():
    from eprjphys.core.ir import BoardOutline, KeepoutRegion, Pad, TraceSegment

    board = board_case()
    board.stackup[1:1] = [
        StackupLayer("Core1", 1, "dielectric", 0.8e-3),
        StackupLayer("Inner", 2, "copper", 35e-6),
    ]
    board.stackup = [replace(layer, index=i) for i, layer in enumerate(board.stackup)]
    board.polygons[1] = replace(board.polygons[1], holes_mm=(((6, 1), (7, 1), (7, 3), (6, 3)),))
    board.polygons.append(CopperPolygon("VCC", "Inner", ((8, 1), (9, 1), (9, 4), (8, 4))))
    board.traces.append(TraceSegment("CLK", "Inner", (5.5, 0), (5.5, 8), 0.2))
    board.keepouts.append(KeepoutRegion("all", ((10, 1), (11, 1), (11, 4), (10, 4))))
    board.pads.append(Pad("U1", "1", "GND", "Top", 11.5, 2.5, 0.6, 0.6))
    board.outline = BoardOutline(board.polygons[0].exterior_mm)
    cfg = scan_config()
    fs = solve_gnd_return_noise_scan(board, cfg).field_snapshots
    grid = fs["grid"]
    ox, oy = grid["origin_mm"]
    allowed = {
        (ox + (i % grid["nx"] + 0.5) * grid["dx_mm"], oy + (i // grid["nx"] + 0.5) * grid["dy_mm"])
        for i, cu, free, edge in fs["trial_vias"]["sites"]
        if cu >= 250 and free >= 400 and edge >= 500
    }
    assert (9.5, 4.5) in allowed
    assert not any((x, 2.5) in allowed for x in [3.5, 5.5, 6.5, 8.5, 10.5, 11.5])
    via = ViaSpec(9.5, 4.5, 0.25, "Top", "Bot", pad_mm=0.5, net="GND")
    pair = (
        ReturnStudy.for_sweep(board, cfg, frequencies_hz=[0, 1e6])
        .preview_sweep(vias=[via], include_fields=True)
        .field_snapshots
    )
    assert len(pair["before"]) == len(pair["after"]) == 2
    assert pair["before"][1]["layers"]["Bot"] != pair["after"][1]["layers"]["Bot"]
