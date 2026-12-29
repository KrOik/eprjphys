"""Local copper updates versus independent meshing and complete sparse solves."""

import base64
from dataclasses import replace

import numpy as np
import pytest
from scipy.sparse import csc_matrix, diags
from scipy.sparse.linalg import spsolve

from eprjphys.core.ir import TraceSegment
from eprjphys.solvers import (
    BoardDiscretization,
    CopperCellEdit,
    DcViaStudy,
    RebuildRequiredError,
    ReturnStudy,
)
from eprjphys.solvers.copper_preview import _trace_cells
from eprjphys.solvers.field_operator import BranchResponse
from eprjphys.solvers.gnd_return import parse_gnd_scan_config, solve_gnd_return_noise_scan
from eprjphys.solvers.return_linear import local_inverse
from test_field_studies import board_case, dc_model, scan_config


@pytest.mark.parametrize("size", [4, 80])
def test_augmented_block_multiple_rhs_and_signed_delta(size):
    rng = np.random.default_rng(140)
    a = np.diag(np.arange(1, size + 1, dtype=complex))
    rhs = rng.normal(size=(size, 2)) + 1j
    response = BranchResponse(csc_matrix(a), rhs)
    u = np.r_[np.arange(size), size, size + 1, -1]
    v = np.r_[np.full(size, size), size + 1, 0, size + 1]
    inc = np.eye(size + 3)[u, :-1].T - np.eye(size + 3)[v, :-1].T
    offset = rng.normal(size=(len(u), 2))
    for scale in (1, 0.7):
        d = np.eye(len(u), dtype=complex) * scale * (1 + 2j)
        d[0, 0] = -0.05
        d[0, 1] = d[1, 0] = 0.03j
        trial, residual = response.evaluate(u, v, d, offset, new_nodes=2)
        direct = np.linalg.solve(
            np.pad(a, (0, 2)) + inc @ d @ inc.T,
            np.pad(rhs, ((0, 2), (0, 0))) - inc @ d @ offset,
        )
        np.testing.assert_allclose(trial, direct, atol=1e-9)
        assert residual < 1e-9


@pytest.mark.parametrize("width", [0.66, 1.2])
def test_widen_across_grid_corner_matches_rebuilt_cells(width):
    board = board_case()
    board.polygons.pop()
    trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
    board.traces.append(trace)
    changed = replace(board, traces=[replace(trace, width_mm=width)])
    mesh = BoardDiscretization(board, 1.0).copper("GND")
    rebuilt = BoardDiscretization(changed, 1.0).copper("GND")
    actual = np.where(mesh.copper_mask, mesh.conductance_scale, 0.0)
    for pos, scale in _trace_cells(mesh, trace, width).items():
        actual[pos] = scale
    expected = np.where(rebuilt.copper_mask, rebuilt.conductance_scale, 0.0)
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("widen", [False, True])
def test_local_sheet_changes_against_rebuild(monkeypatch, widen):
    board, cfg = board_case(), scan_config()
    if widen:
        trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
        board.polygons.pop()
        board.traces.append(trace)
        changed = replace(board, traces=[replace(trace, width_mm=0.66)])
        edits = dict(trace_widths_mm={trace: 0.66})
    else:
        changed = replace(board, polygons=board.polygons.copy())
        hole = ((7, 3), (10, 3), (10, 4), (7, 4), (7, 3))
        board.polygons[0] = replace(board.polygons[0], holes_mm=(hole,))
        edits = dict(copper_cells=[CopperCellEdit("Top", c + 0.5, 3.5) for c in range(7, 10)])
    grid = BoardDiscretization(board, 1.0)
    ref_grid = BoardDiscretization(changed, 1.0)
    dc = DcViaStudy(dc_model(board, grid), "GND")
    full = dc_model(changed, ref_grid).solve_with_temperature()
    freqs = [0.0, 0.00001, 17e6, 250e6]
    cfg.aggressors[0].trace_path_mm = [(3.5, 2.5), (14.5, 3.5)]
    ac = ReturnStudy(board, freqs, cfg, discretization=grid)
    ref = ReturnStudy(changed, freqs, cfg, discretization=ref_grid).preview_sweep(
        include_fields=True
    )
    for target in ("field_operator", "return_linear"):
        monkeypatch.setattr(f"eprjphys.solvers.{target}.splu", lambda *a, **k: pytest.fail("LU"))
    trial = dc.preview(**edits)
    assert trial.saved_mv > 0
    assert trial.updated_loss_w == pytest.approx(full.joule_power_w, rel=1e-8)
    assert trial.updated_drop_mv == pytest.approx(full.max_ir_drop_v * 1e3, rel=1e-8)
    result = ac.preview_sweep(**edits, include_fields=True)
    np.testing.assert_allclose(result.updated_loop_ohm, ref.baseline_loop_ohm, rtol=1e-8)
    np.testing.assert_allclose(result.updated_transfer_ohm, ref.baseline_transfer_ohm, rtol=1e-8)
    assert result.max_residual < 1e-9
    for i in range(len(freqs)):
        for layer in ("Top", "Bot"):
            actual = result.field_snapshots["after"][i]["layers"][layer]
            expected = ref.field_snapshots["before"][i]["layers"][layer]
            np.testing.assert_allclose(
                np.frombuffer(base64.b64decode(actual), "<f4"),
                np.frombuffer(base64.b64decode(expected), "<f4"),
                atol=1e-6,
                rtol=1e-5,
            )
    assert dc.preview().saved_mv == 0
    with pytest.raises(RebuildRequiredError):
        dc.preview(copper_cells=[CopperCellEdit("Bot", 1000, 0)])


def test_reciprocal_port_matrix_uses_transpose_for_complex_network():
    n = 256
    a = diags([-1, 3 + 0.4j, -1], [-1, 0, 1], shape=(n, n), format="csc")
    b = np.zeros((n, 2), complex)
    b[-10, 0], b[-1, 1] = 1, 1j
    op = BranchResponse(a, b, inverse=local_inverse(a))
    u = np.arange(n - 20, n - 1)
    v = u + 1
    incidence = csc_matrix(
        (
            np.tile([1, -1], len(u)),
            (np.stack((u, v), axis=1).ravel(), np.repeat(np.arange(len(u)), 2)),
        ),
        shape=(n, len(u)),
    )
    for scale in (0.2j, 0.1, -0.15):
        x, residual = op.evaluate(u, v, np.full(u.shape, scale))
        assert op._ports is not None and op._responses is None
        reference = spsolve(a + scale * (incidence @ incidence.T), b)
        np.testing.assert_allclose(x, reference, atol=2e-12)
        assert residual < 1e-10


def test_coupled_patch_compresses_many_faces_to_shared_old_endpoints():
    rng = np.random.default_rng(614)
    n, count, new = 80, 126, 6
    matrix = np.diag(np.arange(2, n + 2) + 0.1j)
    rhs = rng.standard_normal((n, 2)) + 0.5j
    op = BranchResponse(csc_matrix(matrix), rhs, inverse=local_inverse(csc_matrix(matrix)))
    u = np.arange(count) % 14
    v = n + np.arange(count) % new
    inc = (np.eye(n + new)[u] - np.eye(n + new)[v]).T
    bias = rng.normal(size=(count, 2))
    delta = np.eye(count, dtype=complex) * (0.3 + 0.5j)
    delta[1, 2] = delta[2, 1] = -0.03j
    for scale in [1, 0.8]:
        x, error = op.evaluate(u, v, scale * delta, bias, new_nodes=new)
        assert op._ports.shape == (14, 14) and op._responses is None
        expected = np.linalg.solve(
            np.pad(matrix, (0, new)) + scale * inc @ delta @ inc.T,
            np.pad(rhs, ((0, new), (0, 0))) - scale * inc @ delta @ bias,
        )
        np.testing.assert_allclose(x, expected, atol=1e-11)
        assert error < 1e-10


def test_seeded_cap_preview_retains_explicit_order_and_reuses_anchors(monkeypatch):
    cfg = scan_config()
    board = board_case()
    freqs = [0, 1e6, 1e4, 1e6, 2e6, 17e6, 44e6, 200e6]
    change = {"C1": 33e-9}
    ref = ReturnStudy(board, freqs, cfg).preview_sweep(capacitance_f=change)
    study = ReturnStudy(board, freqs, replace(cfg, sweep_solver="krylov"))
    monkeypatch.setattr("eprjphys.solvers.return_linear.splu", lambda *a: pytest.fail("LU"))
    current = study.preview_sweep(capacitance_f=change)
    assert list(current.frequencies_hz) == freqs
    assert current.max_residual < 1e-8
    np.testing.assert_allclose(current.updated_loop_ohm, ref.updated_loop_ohm, atol=1e-8)
    np.testing.assert_allclose(current.updated_transfer_ohm, ref.updated_transfer_ohm, atol=1e-8)


@pytest.mark.integration
def test_bridge_width_binding_cache_and_sub_millihertz(enable_trace_widening):
    from eprjphys.server.http_bridge import CachedBoardEntry, _preview_return

    assert parse_gnd_scan_config({"dx_mm": 0.1}).dx_mm == 0.1
    board, cfg = board_case(), replace(scan_config(), f_min_hz=1e-6)
    result = solve_gnd_return_noise_scan(board, cfg).to_dict()
    assert result["frequencies_hz"][:2] == [0, 1e-6]
    assert result["curves"]["transfer_z"]["frequencies_hz"] == result["frequencies_hz"]
    trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
    board.polygons.pop()
    board.traces.append(trace)
    entry = CachedBoardEntry("test", "board", board, None)
    patch = dict(
        kind="widen_trace",
        layer="Bot",
        target_width_mm=0.55,
        segments_mm=[[trace.end_mm, trace.start_mm]],
    )
    req = dict(
        frequency_hz=1e-6,
        gnd_net="GND",
        dx_mm=1.0,
        candidate_patches=[patch],
        reference_point=dict(layer="Top", x_mm=1.5, y_mm=3.5),
        aggressors=[cfg.aggressors[0].to_dict()],
        victims=[cfg.victims[0].to_dict()],
    )
    first = _preview_return(entry, req)
    assert first["ok"] and first["candidate_count"] == 1 and not first["study_cache_hit"]
    assert first["frequencies_hz"] == [1e-6]
    patch["target_width_mm"] = 0.7
    second = _preview_return(entry, req)
    assert second["study_cache_hit"] and second["updated_loop_mohm"] != first["updated_loop_mohm"]
    patch["segments_mm"] = [[[100, 0], [110, 0]]]
    assert _preview_return(entry, req)["rebuild_required"]


def test_capacitive_modes_use_separated_complex_anchors(monkeypatch):
    from eprjphys.adapters import load_board
    from eprjphys.solvers import gnd_return as gnd

    board = load_board("src/eprjphys/demo/eprjphys_demo.epro2")
    cfg = gnd.GndReturnScanConfig(dx_mm=2, sweep_solver="krylov", n_points=33)
    original = gnd._assemble_and_solve_frequency

    def compare(*args, **kwargs):
        trial = original(*args, **kwargs)
        reference = original(*args, **dict(kwargs, sweep=None))
        for actual, expected in zip(trial[:6], reference[:6], strict=True):
            np.testing.assert_allclose(actual, expected, rtol=2e-6, atol=5e-8)
        return trial

    monkeypatch.setattr(gnd, "_assemble_and_solve_frequency", compare)
    res = gnd.solve_gnd_return_noise_scan(board, cfg)
    anchors = res.summary["anchor_frequencies_hz"]
    assert len(anchors) in (3, 4)
    assert anchors[0] == cfg.f_min_hz < anchors[1] < anchors[2] == cfg.f_max_hz
    assert res.summary["reduced_points"] >= 24
    assert res.summary["max_leakage_a_per_amp"] == 0
    assert res.summary["max_kcl_residual_a"] < 1e-8
