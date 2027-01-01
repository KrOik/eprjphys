"""Schur complement DC stamp equivalence invariants and demo-board CLI/MCP integration checks."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from scipy.sparse import block_diag, bmat, csr_matrix, hstack
from scipy.sparse.linalg import spsolve
from shapely.geometry import Point, box

from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.solvers import (
    CachedDCIRModel,
    ContactCalibration,
    CoupledRoiConfig,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_coupled_electro_thermal_25d,
    solve_dc_ir_25d,
)
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_contacts import effective_radius_mm

# ===========================================================================
# Source: test_schur_dc.py
# ===========================================================================


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    reset_default_tracker()
    yield
    reset_default_tracker()


def _bridge(radius=0.43, *, slot=True):
    """Common left electrode. Sink in the middle of the right end column."""
    poly = box(0, 0, 6, 3)
    if slot:
        poly = poly.difference(box(1, 1, 5, 2))
    if radius:
        for y in (2, 3):
            poly = poly.difference(Point(2.5, y).buffer(radius, quad_segs=8))
    return CachedDCIRModel.from_specs(
        [LayerCopperSpec("Top", 35e-6, polygons=[poly])],
        [TerminalSpec("J1", "Top", box(0.1, 0.05, 0.3, 2.95), voltage_v=3.3)],
        [
            TerminalSpec(
                "U1", "Top", (5.5, 1.5) if slot else box(5.7, 0.05, 5.9, 2.95), current_a=1.0
            )
        ],
        dx_mm=1,
        dy_mm=1,
        bounds_mm=(0.0, 0.0, 6.0, 3.0),
    )


def _direct_check(model, result, temp=25.0):
    """Assemble every surviving copper, trace, contact and multiplier in ONE matrix.

    This verification path never factors a subdomain or builds its response. Eliminate
    fixed nodes after assembly (including nonzero source shifts); compare every solved
    node, opening potential and oriented reaction exposed by the public result.
    """
    engine = model._adaptive_dc
    patches = engine.selection[0]
    coarse = engine.coarse
    tc = model._prepare_temp_field(temp)
    temperature = model.mesh.node_values(tc)
    _, sigma = model.mesh._sigma_nodes(tc)
    sheet = sigma * model.thicknesses_m[model.copper_coords[:, 0]]
    op = coarse.evaluate(temperature, sheet)
    exterior = ~np.logical_or.reduce([p.interior for p in patches])
    retained = ~np.logical_or.reduce([p.rows for p in patches])
    diff = coarse.diff[retained][:, exterior]
    outside = diff.T @ op.metric[retained][:, retained] @ diff
    subnets = [p.fine for p in patches]
    stiffness = block_diag(
        [outside] + [s.evaluate(temperature, sheet).matrix for s in subnets], format="csr"
    )
    fixed = np.concatenate([coarse.fixed[exterior]] + [s.fixed for s in subnets])
    loads = np.concatenate([coarse.load[exterior]] + [s.load for s in subnets])
    free = np.isnan(fixed)
    interface = np.concatenate([p.interface for p in patches])
    trace = np.searchsorted(np.flatnonzero(exterior), interface)
    m = len(trace)
    selector = csr_matrix((np.ones(m), trace, np.arange(m + 1)), shape=(m, exterior.sum()))
    continuity = hstack([-selector, block_diag([s.mean for s in subnets])], format="csr")
    # KKT in physical voltages shifted by the source; C v_fine - E v_coarse = 0.
    system = bmat(
        [[stiffness[free][:, free], -continuity[:, free].T], [continuity[:, free], None]],
        format="csc",
    )
    rhs = np.r_[
        loads[free] - stiffness[free][:, ~free] @ fixed[~free], -continuity[:, ~free] @ fixed[~free]
    ]
    reference = spsolve(system, rhs)
    assert np.max(abs(system @ reference - rhs)) < 1.0e-10
    v = fixed.copy()
    v[free] = reference[: free.sum()]
    exterior_ids = coarse.grid.parent[exterior[: coarse.n]]
    r = result.roi_refinement
    combined = np.concatenate(
        [
            result.node_voltage_v[exterior_ids],
            *[s.fine_result.node_voltage_v for s in r.rois],
            *[np.asarray(s.interface_voltages_v) for s in r.rois],
        ]
    )
    starts = np.cumsum([exterior.sum()] + [s.n_dofs for s in subnets])
    exact = np.concatenate(
        [
            v[: len(exterior_ids)],
            *[v[offset : offset + s.n] for s, offset in zip(subnets, starts[:-1], strict=True)],
            v[trace],
        ]
    )
    error = np.max(abs(combined - (exact + model.v_ref)))
    assert error < 1.0e-10
    if m:
        q = np.concatenate([s.interface_currents_a for s in r.rois])
        assert np.max(abs(q - reference[-m:])) < 1.0e-10
    assert result.balance.passed
    assert all(s.fine_result.balance.passed for s in r.rois)
    assert r.interface_residual_a < 1.0e-10
    assert result.balance.max_node_imbalance_a < 1.0e-10
    assert abs(float(v @ (stiffness @ v)) - result.joule_power_w) < 1.0e-10
    return error


@pytest.mark.analytical
def test_neck_reaction_redistributes_against_independent_sheet_and_direct_mixed_grid():
    from scripts.benchmark_cut_cell import bridge_conductance

    model = _bridge()
    result = model.solve_with_temperature(coupled_roi=CoupledRoiConfig(max_rois=1, factor=16))
    r = result.roi_refinement
    row, col, eta = r.dual_indicators[0]
    assert (row, col) == (2, 2)
    assert r.probe_count > 1
    # Both branches have five horizontal and one vertical square. Replace only
    # one upper square by an independently discretized antipad neck.
    g0, g2, g16 = (bridge_conductance(0.0, n) for n in (1, 2, 16))
    sheet = copper_resistivity(25.0) / 35e-6
    old = 6 / (11 + 1 / g0)
    new = 6 / (11 + 1 / g16)
    assert eta == pytest.approx(sheet * (old / g0) ** 2 * abs(g0 - g2), rel=1.0e-8)
    assert r.coarse_result.sink_avg_ir_drop_v == pytest.approx(6 * sheet * (1 - old), rel=1.0e-9)
    assert result.sink_avg_ir_drop_v == pytest.approx(6 * sheet * (1 - new), rel=1.0e-9)
    assert old - new > 0.04
    assert r.rois[0].interface_currents_a == pytest.approx((new, -new), abs=1.0e-10)
    assert r.rois[0].coarse_roi_drop_mv == pytest.approx(1e3 * old * sheet / g0)
    # The voltage constraint is the opening mean, not an equipotential rim.
    span = np.ptp(r.rois[0].interface_voltages_v)
    assert span == pytest.approx(new * sheet / g16, abs=1.0e-10)
    assert r.rois[0].fine_roi_drop_mv >= 1e3 * span - 1e-9
    # Downstream current, outside the refined window, must also change.
    g = result.voltage_v[0, 2]
    assert (g[3] - g[4]) / sheet == pytest.approx(new, abs=1.0e-10)
    assert r.total_delta_v_correction_mv == pytest.approx(6.0e3 * sheet * (old - new))
    _direct_check(model, result)


@pytest.mark.analytical
def test_narrow_neck_convergence_is_distinct_from_algebraic_residual():
    from scripts.benchmark_cut_cell import bridge_conductance

    model = _bridge()
    sheet = copper_resistivity(25.0) / 35e-6
    # This is an independent local reference, not a claim about a continuum limit.
    ref = 6 / (11 + 1 / bridge_conductance(0.0, 32))
    errors = []
    for n in (2, 4, 8, 16):
        dc = model.solve_with_temperature(coupled_roi=CoupledRoiConfig(max_rois=1, factor=n))
        current = dc.roi_refinement.rois[0].interface_currents_a[0]
        assert dc.balance.max_node_imbalance_a < 1.0e-10
        assert dc.sink_avg_ir_drop_v == pytest.approx(6 * sheet * (1 - current))
        errors.append(abs(current - ref))
    assert np.all(np.diff(errors) < 0)
    assert errors[-1] < 0.003 * ref


@pytest.mark.analytical
def test_uniform_linear_field_does_not_trigger_dual_marking():
    model = _bridge(radius=0.0, slot=False)
    dc = model.solve_with_temperature(coupled_roi=CoupledRoiConfig(min_eta_v=0))
    assert dc.roi_refinement.probe_count > 0
    assert dc.roi_refinement.dual_indicators == ()
    assert not dc.roi_refinement.rois and dc.roi_refinement.interface_size == 0
    assert dc.sink_avg_ir_drop_v == pytest.approx(copper_resistivity(25.0) / 35e-6 * 5 / 3)
    assert dc.balance.passed


@pytest.mark.analytical
@pytest.mark.parametrize(
    "rois",
    [
        ((1, 0, 2, 3), (2, 0, 3, 3), (3, 0, 4, 3)),  # joint correction with shared traces
        ((2, 2, 3, 3), (5, 0, 6, 3)),  # second patch carries the actual load
        ((0, 0, 6, 3),),  # full replacement, no artificial traces
    ],
)
def test_joint_solve_with_duplicate_or_empty_interfaces(rois):
    model = _bridge()
    tc = np.linspace(23, 83, 18).reshape(1, 3, 6)
    result = model.solve_with_temperature(tc, coupled_roi=CoupledRoiConfig(rois=rois))
    assert len(result.roi_refinement.rois) == len(rois)
    _direct_check(model, result, tc)


@pytest.mark.analytical
def test_two_openings_same_coarse_face_and_touching_antipads():
    poly = box(0, 0, 6, 1).difference(box(1.65, 0.20, 2.40, 0.75))
    model = CachedDCIRModel.from_specs(
        [LayerCopperSpec("Top", 35e-6, polygons=[poly])],
        [TerminalSpec("SRC", "Top", (0.5, 0.5), voltage_v=1.0)],
        [TerminalSpec("SNK", "Top", (5.5, 0.5), current_a=1.0)],
        dx_mm=1,
        dy_mm=1,
        bounds_mm=(0, 0, 6, 1),
    )
    result = model.solve_with_temperature(
        coupled_roi=CoupledRoiConfig(rois=((2, 0, 3, 1),), factor=8)
    )
    (patch,) = model._adaptive_dc.selection[0]
    assert len(patch.interface) == 3
    np.testing.assert_allclose(patch.fine.mean.sum(axis=1), 1.0, atol=1.0e-13)
    assert np.all(patch.fine.mean.data > 0)
    assert np.any(np.isclose(patch.fine.mean.data, 0.075 / 0.2))
    _direct_check(model, result)

    split = _bridge(0.5)
    closed = split.solve_with_temperature(coupled_roi=CoupledRoiConfig(rois=((2, 2, 3, 3),)))
    assert np.max(abs(np.array(closed.roi_refinement.rois[0].interface_currents_a))) < 1.0e-10
    assert closed.sink_avg_ir_drop_v == pytest.approx(6 * copper_resistivity(25.0) / 35e-6)
    _direct_check(split, closed)


def _planes():
    layers = [
        LayerCopperSpec(name, 35e-6, polygons=[box(0, 0, 8, 4)], z_mm=z)
        for name, z in (("Top", 0.0), ("Mid", 0.45), ("Bot", 1.0))
    ]
    vias = [
        ViaSpec(x, y, 0.3, "Top", "Bot", pad_mm=0.6, via_id=label)
        for x, y, label in ((3.0, 2.0, "a"), (5.5, 2.5, "b"))
    ]
    return dict(
        layers=layers,
        sources=[TerminalSpec("SRC", "Top", (1.0, 1.5), voltage_v=3.3)],
        sinks=[
            TerminalSpec("LOAD", "Bot", (7.0, 2.0), current_a=2.0),
            TerminalSpec("TAP", "Mid", (6.0, 1.0), current_a=0.35),
        ],
        vias=vias,
        dx_mm=0.5,
        dy_mm=0.5,
        bounds_mm=(0.0, 0.0, 8.0, 4.0),
    )


@pytest.mark.analytical
def test_crossing_barrel_expansion_and_multilayer_heat_balance():
    cfg = CoupledRoiConfig(rois=((2.9, 1.95, 3.0, 2.0), (3.04, 2.01, 3.1, 2.1)), factor=3)
    calibration = ContactCalibration(port_radius_mm=0.1, strict=True)
    model = CachedDCIRModel.from_specs(**_planes())
    cold = model.solve_with_temperature(coupled_roi=cfg, contact_calibration=calibration)
    _direct_check(model, cold)
    (roi,) = cold.roi_refinement.rois
    b = roi.roi_box
    assert b.xmin_mm <= 2.7 and b.xmax_mm >= 3.3 and b.ymin_mm <= 1.7 and b.ymax_mm >= 2.3
    assert [v.via_id for v in roi.fine_result.via_currents] == ["a"]
    assert cold.contact_calibration["via_contacts"] == 6  # not two per layer pair
    assert cold.contact_calibration["port_contacts"] == 3
    assert sum(v.contact_power_w for v in cold.via_currents) == pytest.approx(
        cold.contact_calibration["via_contact_power_w"]
    )
    for key, current in ((("Top", "Mid"), 2.35), (("Mid", "Bot"), 2.0)):
        assert sum(v.segment_currents_a[key] for v in cold.via_currents) == pytest.approx(
            current, abs=1.0e-10
        )
    assert (
        abs(
            cold.via_currents[1].current_a
            - cold.roi_refinement.coarse_result.via_currents[1].current_a
        )
        > 1.0e-6
    )
    coupled = solve_coupled_electro_thermal_25d(
        **_planes(), coupled_roi=cfg, contact_calibration=calibration, tol_c=0.001
    )
    dc = coupled.final_ir_result
    th = coupled.thermal_result
    assert coupled.converged and coupled.iterations > 1 and th.boundary_converged
    assert dc.joule_power_w > cold.joule_power_w
    assert dc.balance.passed and dc.balance.work_error_w < 1.0e-10
    assert dc.joule_power_w == pytest.approx(
        dc.total_current_a * dc.sink_avg_ir_drop_v, abs=1.0e-10
    )
    assert np.min(dc.joule_power_map_w) >= 0
    np.testing.assert_allclose(th.power_map_w, dc.joule_power_map_w, atol=1.0e-12)
    assert abs(th.heat_balance_error_w) < 1.0e-7
    assert th.total_power_w == pytest.approx(dc.joule_power_w, abs=1.0e-11)


@pytest.mark.analytical
def test_dual_marks_both_interior_barrels_and_preserves_the_passive_stencil():
    model = CachedDCIRModel.from_specs(**_planes())
    result = model.solve_with_temperature(
        coupled_roi=CoupledRoiConfig(max_probes=16, max_rois=2),
        contact_calibration=ContactCalibration(port_radius_mm=0.1, strict=True),
    )
    r = result.roi_refinement
    assert len(r.rois) == 2
    assert sorted(v.via_id for p in r.rois for v in p.fine_result.via_currents) == ["a", "b"]
    assert result.contact_calibration["via_contacts"] == 6
    assert result.contact_calibration["port_contacts"] == 3
    assert result.contact_calibration["native_fallbacks"] == 0
    _direct_check(model, result)


@pytest.mark.analytical
def test_native_port_fallback_count_does_not_grow_when_a_terminal_is_split():
    model = _bridge(0.0, slot=False)
    result = model.solve_with_temperature(
        coupled_roi=CoupledRoiConfig(rois=((0.0, 0.0, 1.0, 1.0), (5.0, 1.0, 6.0, 2.0))),
        contact_calibration=ContactCalibration(vias=False, port_radius_mm=0.1),
    )
    assert result.contact_calibration["native_fallbacks"] == 2
    assert result.total_current_a == pytest.approx(1.0)
    _direct_check(model, result)


@pytest.mark.analytical
def test_log_calibration_matches_independent_ablation_and_two_via_split():
    from scripts.benchmark_via_contact import measure, study

    calibrated, split, raw = [], [], []
    for h in (0.5, 0.2, 0.125):
        model = study(h)
        baseline = model.solve_with_temperature()
        raw.append(baseline.effective_resistance_ohm)
        for via, port in ((True, False), (False, True), (True, True)):
            config = ContactCalibration(vias=via, port_radius_mm=0.1 if port else None, strict=True)
            dc = model.solve_with_temperature(contact_calibration=config)
            reference = measure(model, via=via, ports=port)
            assert dc.effective_resistance_ohm * 1.0e3 == pytest.approx(
                reference.resistance_mohm, abs=1.0e-9
            )
            assert dc.sink_avg_ir_drop_v == pytest.approx(dc.joule_power_w, abs=1.0e-11)
            assert dc.balance.passed and dc.balance.max_node_imbalance_a < 1.0e-10
            assert dc.contact_calibration["via_contacts"] == 2 * int(via)
            assert dc.contact_calibration["port_contacts"] == 2 * int(port)
            if via and port:
                calibrated.append(dc.effective_resistance_ohm)
                pair = study(h, second_via=True)
                out = pair.solve_with_temperature(contact_calibration=config)
                split.append(out.via_currents[0].current_a)
                assert sum(v.current_a for v in out.via_currents) == pytest.approx(1.0, abs=1.0e-10)
                actual = [v.current_a for v in out.via_currents]
                assert actual == pytest.approx(
                    measure(pair, via=True, ports=True).currents_a, abs=1.0e-10
                )
        # A cached adaptive solve never overwrites the default graph or excitation.
        assert model.solve_with_temperature().effective_resistance_ohm == pytest.approx(raw[-1])
        assert baseline.contact_calibration is None and baseline.roi_refinement is None
    assert abs(raw[0] / raw[-1] - 1) > 0.10
    assert np.ptp(calibrated) / calibrated[-1] < 5.0e-4
    assert np.ptp(split) < 1.0e-5


@pytest.mark.analytical
def test_projection_moments_passivity_and_error_paths():
    assert effective_radius_mm(np.array([[0, 0]]), 1.0) == pytest.approx(0.19851, abs=1.0e-5)
    for bad in ([0.1, 0.2], [-0.5, 1.5]):
        with pytest.raises(ValueError, match="weights"):
            effective_radius_mm(np.array([[0, 0], [0, 1]]), 1.0, weights=bad)
    args = _planes()
    args["sources"] = [TerminalSpec("SRC", "Top", (1.12, 1.54), voltage_v=3.3)]
    model = CachedDCIRModel.from_specs(**args)
    model.solve_with_temperature(
        contact_calibration=ContactCalibration(port_radius_mm=0.1, strict=True)
    )
    net = model._adaptive_dc.coarse
    p = next(c.projection for c in net.contacts if c.via_index is None)
    _, row, col = net.grid.coords[p.ids].T
    assert p.weights @ net.grid.xs[col] == pytest.approx(1.12, abs=1.0e-10)
    assert p.weights @ net.grid.ys[row] == pytest.approx(1.54, abs=1.0e-10)
    assert p.squares > 0 and np.min(p.weights) >= 0
    cfg = ContactCalibration(vias=False, port_radius_mm=0.1)
    unsafe = _bridge().solve_with_temperature(contact_calibration=cfg)
    assert unsafe.contact_calibration["native_fallbacks"] > 0
    assert unsafe.balance.passed
    with pytest.raises(ValueError, match="intact"):
        _bridge().solve_with_temperature(
            contact_calibration=ContactCalibration(port_radius_mm=0.1, strict=True)
        )
    for kwargs in (
        {"factor": 1},
        {"factor": -5},
        {"min_eta_v": np.nan},
        {"rois": ((3.0, 1.0, 2.0, 2.0),)},
        {"max_rois": 0},
    ):
        with pytest.raises(ValueError):
            CoupledRoiConfig(**kwargs)
    for name in ("max_fine_cells", "max_interface_dofs"):
        with pytest.raises(ValueError, match=name):
            _bridge().solve_with_temperature(
                coupled_roi=CoupledRoiConfig(rois=((2, 2, 3, 3),), **{name: 1})
            )


@pytest.mark.analytical
def test_terminal_inside_loaded_patch_and_source_offset():
    # Both the Dirichlet part and prescribed current contribute to the affine response.
    args = _planes()
    args["sources"].append(TerminalSpec("SRC2", "Top", (6.5, 3.0), voltage_v=3.2997))
    cfg = CoupledRoiConfig(rois=((5.9, 0.9, 7.1, 3.1),), factor=2)
    model = CachedDCIRModel.from_specs(**args)
    result = model.solve_with_temperature(coupled_roi=cfg)
    assert set(result.sink_voltages_v) == {"LOAD", "TAP"}
    assert result.source_current_a == pytest.approx(2.35, abs=1.0e-10)
    _direct_check(model, result)


@pytest.mark.analytical
def test_mask_only_keeps_native_connectivity():
    dc = solve_dc_ir_25d(
        [LayerCopperSpec("L", 35e-6, copper_mask=np.ones((3, 9), bool))],
        [TerminalSpec("s", "L", (0.5, 1.5), voltage_v=1.0)],
        [TerminalSpec("t", "L", (8.5, 1.5), current_a=1.0)],
        dx_mm=1,
        dy_mm=1,
        bounds_mm=(0, 0, 9, 3),
        coupled_roi=CoupledRoiConfig(rois=((2, 1, 3, 2),)),
    )
    assert dc.balance.passed
    assert dc.roi_refinement.rois[0].fine_result.active_cell_count == 16


@pytest.mark.analytical
def test_stage_privacy_and_opt_out(tmp_path, monkeypatch):
    from eprjphys.core.telemetry import TELEMETRY_SPOOL_FILENAME, get_telemetry_tracker

    for var in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)
    cfg = CoupledRoiConfig(max_rois=1)
    _bridge().solve_with_temperature(
        coupled_roi=cfg, contact_calibration=ContactCalibration(port_radius_mm=0.1)
    )
    tracker = get_telemetry_tracker()
    spool = tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME
    raw = spool.read_text(encoding="utf8")
    assert all(
        name in raw
        for name in ("solver.dc_contact_calibration", "solver.roi_dual_flux", "solver.roi_schur")
    )
    assert all(term not in raw for term in ("J1", "U1", "Top", str(tmp_path)))
    for line in raw.splitlines():
        record = json.loads(line)
        assert "nodes_bucket" in record["properties"]
    for var, value in (("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")):
        monkeypatch.setenv(var, value)
        reset_default_tracker()
        _bridge().solve_with_temperature(coupled_roi=cfg)
        assert spool.read_text(encoding="utf8") == raw
        monkeypatch.delenv(var)


@pytest.mark.integration
def test_official_board_cli_mcp_and_offline_report(enable_auto_watermark, tmp_path, capsys):
    from conftest import McpSyncTestClient
    from eprjphys.cli.main import main
    from eprjphys.pipeline import run_report

    board = (
        Path(__file__).resolve().parents[3] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
    )
    target = tmp_path / "solve.json"
    assert (
        main(
            [
                "power",
                "solve",
                str(board),
                "--engine",
                "local",
                "--roi-bc-mode",
                "schur",
                "--coupled",
                "--calibrate-vias",
                "--port-radius-mm",
                "0.1",
                "--skip-return-path",
                "--out-json",
                str(target),
            ]
        )
        == 0
    )
    capsys.readouterr()
    solved = json.loads(target.read_text(encoding="utf8"))
    assert verify_structured_dict(solved).surface == "cli"
    assert solved["dc_checks"]["balance_passed"] and solved["electro_thermal"]["converged"]
    roi = solved["roi_refinement"]
    assert roi["bc_mode"] == "schur" and roi["interface_size"] > 0 and roi["probe_count"] > 0
    # +5V routes through series vias V1 and V2, so KCL enforces identical via current before/after ROI.
    assert roi["max_via_delta_a"] == pytest.approx(0.0, abs=1e-6)
    assert abs(roi["coupled_sink_drop_mv"] - roi["coarse_sink_drop_mv"]) > 0.1
    assert solved["sink_avg_ir_drop_mv"] == pytest.approx(roi["coupled_sink_drop_mv"], abs=0.001)
    assert solved["contact_calibration"]["native_fallbacks"] > 0
    response = McpSyncTestClient().call_dict(
        "eprjphys_power_solve",
        {
            "board_path": str(board),
            "roi_bc_mode": "schur",
            "calibrate_vias": True,
            "port_radius_mm": 0.1,
            "coupled": True,
            "skip_return_path": True,
            "response_detail": "full",
        },
    )
    assert response["ok"], response
    assert response["roi_refinement"] == roi
    assert verify_structured_dict(response).surface == "mcp"
    html = tmp_path / "report.html"
    report = run_report(board, html, roi_bc_mode="schur", skip_return_path=True)
    assert report["roi_refinement"]["balance_passed"]
    assert verify_structured_dict(report).surface == "cli"
    doc = html.read_text(encoding="utf8")
    assert 'id="adaptive-dc"' in doc and "平均负载压降" in doc and "data-ep-seal" in doc


@pytest.mark.analytical
def test_large_contact_radius_projects_onto_intact_rim_when_fine_grid_resolves_interior():
    layers = [
        LayerCopperSpec("Top", 35e-6, polygons=[box(0, 0, 10, 10)], z_mm=0.0),
        LayerCopperSpec("Bot", 35e-6, polygons=[box(0, 0, 10, 10)], z_mm=1.0),
    ]
    vias = [ViaSpec(5.07, 4.93, 0.6, "Top", "Bot", pad_mm=0.7, via_id="V1")]
    sources = [TerminalSpec("S", "Top", (2.0, 5.0), voltage_v=3.3)]
    sinks = [TerminalSpec("L", "Bot", (8.0, 5.0), current_a=1.0)]
    calibration = ContactCalibration(vias=True, port_radius_mm=0.5, strict=True)

    resistances = []
    for h in (0.5, 0.25, 0.125, 0.0625):
        mono = CachedDCIRModel.from_specs(
            layers, sources, sinks, vias=vias, dx_mm=h, dy_mm=h, bounds_mm=(0, 0, 10, 10)
        ).solve_with_temperature(contact_calibration=calibration)
        assert mono.balance.passed
        assert mono.contact_calibration["via_contacts"] == 2
        assert mono.contact_calibration["port_contacts"] == 2
        assert mono.contact_calibration["native_fallbacks"] == 0
        resistances.append(mono.effective_resistance_ohm)
    assert np.ptp(resistances) / resistances[-1] < 5.0e-4

    model = CachedDCIRModel.from_specs(
        layers, sources, sinks, vias=vias, dx_mm=0.25, dy_mm=0.25, bounds_mm=(0, 0, 10, 10)
    )
    coupled = model.solve_with_temperature(
        coupled_roi=CoupledRoiConfig(factor=8, max_rois=1),
        contact_calibration=calibration,
    )
    assert coupled.contact_calibration["via_contacts"] == 2
    assert coupled.contact_calibration["port_contacts"] == 2
    assert coupled.contact_calibration["native_fallbacks"] == 0
    _direct_check(model, coupled)


@pytest.mark.analytical
def test_large_canvas_offset_preserves_cut_cell_openings_and_drop():
    from shapely.affinity import translate

    def _solve_at(offset_mm: float):
        poly = box(0, 0, 0.6, 0.3).difference(box(0.1, 0.1, 0.5, 0.2))
        for y in (0.2, 0.3):
            poly = poly.difference(Point(0.25, y).buffer(0.043, quad_segs=8))
        poly = translate(poly, xoff=offset_mm, yoff=offset_mm)
        src_box = translate(box(0.01, 0.005, 0.03, 0.295), xoff=offset_mm, yoff=offset_mm)
        model = CachedDCIRModel.from_specs(
            [LayerCopperSpec("Top", 35e-6, polygons=[poly])],
            [TerminalSpec("J1", "Top", src_box, voltage_v=3.3)],
            [TerminalSpec("U1", "Top", (offset_mm + 0.55, offset_mm + 0.15), current_a=1.0)],
            dx_mm=0.1,
            dy_mm=0.1,
            bounds_mm=(offset_mm, offset_mm, offset_mm + 0.6, offset_mm + 0.3),
        )
        cfg = CoupledRoiConfig(
            rois=((offset_mm + 0.2, offset_mm + 0.2, offset_mm + 0.3, offset_mm + 0.3),),
            factor=16,
        )
        res = model.solve_with_temperature(coupled_roi=cfg)
        _direct_check(model, res)
        return res

    origin = _solve_at(0.0)
    shifted = _solve_at(200_000.0)
    assert shifted.sink_avg_ir_drop_v == pytest.approx(origin.sink_avg_ir_drop_v, rel=1.0e-9)


@pytest.mark.integration
def test_loop_gnd_forwards_schur_and_contact_calibration():
    from eprjphys.pipeline import run_analyze

    board = (
        Path(__file__).resolve().parents[3] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
    )
    solved = run_analyze(
        board,
        roi_bc_mode="schur",
        calibrate_vias=True,
        port_radius_mm=0.1,
        include_loop_gnd=True,
        skip_return_path=True,
    )
    loop = solved["loop_ir"]
    assert loop["bc_mode"] == "schur"
    assert loop["calibrated"] is True
    assert loop["power_drop_mv"] == pytest.approx(solved["max_ir_drop_mv"], abs=0.005)
