"""Independent checks of sweep, floating modes and copper response."""

from dataclasses import replace

import numpy as np
import pytest
from scipy.sparse import csc_matrix

from eprjphys.core.ir import BoardOutline, CopperPolygon, TraceSegment
from eprjphys.solvers import (
    BoardDiscretization,
    CopperCellEdit,
    DcViaStudy,
    RebuildRequiredError,
    ReturnStudy,
)
from eprjphys.solvers import gnd_return as gnd
from eprjphys.solvers.field_operator import BranchResponse
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern, ScaledLU, peak_samples
from test_field_studies import board_case, dc_model, scan_config


@pytest.mark.parametrize("fallback", [False, True])
def test_large_return_sheet_pivoting_preserves_kcl(monkeypatch, fallback):
    from scipy.sparse import diags

    from eprjphys.solvers import return_linear

    n = 2048
    matrix = diags([-1, 2 + 0.002j, -1], [-1, 0, 1], shape=(n, n), format="csc")
    rhs = np.zeros((n, 2), complex)
    rhs[n // 2, 0], rhs[n // 3, 1] = 1, 1j
    original = return_linear.splu
    calls = []

    def factor(a, **kw):
        calls.append(kw.get("options", {}).get("SymmetricMode", False))
        if fallback and len(calls) == 1:
            raise RuntimeError("pivot failed")
        return original(a, **kw)

    monkeypatch.setattr(return_linear, "splu", factor)
    result = ScaledLU(matrix).solve(rhs)
    assert calls == ([True, False] if fallback else [True])
    np.testing.assert_allclose(matrix @ result, rhs, atol=1e-10)


@pytest.mark.parametrize("count", [6, 70])
def test_augmented_reciprocal_network_multiple_sources(count, monkeypatch):
    rng = np.random.default_rng(8)
    a = np.diag(np.linspace(3, 6, 15) + 0.1j)
    rhs = rng.normal(size=(15, 2)) + 1j * rng.normal(size=(15, 2))
    op = BranchResponse(csc_matrix(a), rhs)
    monkeypatch.setattr("eprjphys.solvers.field_operator.splu", lambda *a: pytest.fail("LU"))
    u = np.r_[0, 4, 15, 16, 9, -1, rng.integers(0, 14, size=count - 6)]
    v = np.r_[1, 15, 16, 11, -1, 15, rng.integers(0, 14, size=count - 6)]
    delta = rng.uniform(0.1, 0.5, count) + 0.1j
    delta[0] *= -1
    offset = rng.normal(size=(count, 2)) + 1j * rng.normal(size=(count, 2))
    incidence = (np.eye(18)[u] - np.eye(18)[v])[:, :-1].T
    for multiplier in (1, 0.5, 1):
        d = multiplier * delta
        trial, residual = op.evaluate(u, v, d, offset, new_nodes=2)
        matrix = np.pad(a, ((0, 2), (0, 2))) + (incidence * d) @ incidence.T
        loads = np.pad(rhs, ((0, 2), (0, 0))) - (incidence * d) @ offset
        np.testing.assert_allclose(trial, np.linalg.solve(matrix, loads), atol=2e-10)
        assert residual < 1e-8
    with pytest.raises(RebuildRequiredError):
        op.evaluate(np.array([15, 16]), np.array([16, 15]), np.ones(2), new_nodes=2)


def test_extremely_weak_capacitive_island_and_disconnected_gauge():
    # Node 0 is ground. Nodes 1--2 form a conductor fed by two capacitors.
    # Nodes 3--4 form a truly floating neutral pair.
    u, v = np.array([1, 3, 0, 0]), np.array([2, 4, 1, 2])
    pat = ReturnPattern(5, u, v, np.arange(5) == 0, 2, [True, True])
    assert pat.gauges == 1
    for f in (1e-12, 1e-3, 1e4):
        cap = 2j * np.pi * f * 1e-12
        weights = np.array([2000.0, 400.0, cap, cap])
        a = pat.assemble(weights)
        rhs = np.array([[0, 1, 0, 1, -1]], complex).T
        x = ScaledLU(pat.project(a, weights)).solve(pat.restrict(rhs))
        voltage, local = pat.recover(x)
        assert cap * (voltage[1, 0] + voltage[2, 0]) == pytest.approx(1)
        assert 2000 * (local[1, 0] - local[2, 0]) == pytest.approx(0.5)
        assert pat.residual(a, weights, rhs, voltage, local) < 1e-10
        rhs[4, 0] = 0
        assert pat.residual(a, weights, rhs, voltage, local) >= 1


@pytest.mark.parametrize("info", [0, 2])
def test_seeded_branch_rechecks_each_rhs_and_recovers_from_bad_anchor(monkeypatch, info):
    """Both a false success and a failed GMRES must retry on the original operator."""
    from eprjphys.solvers import return_linear

    pat = ReturnPattern(3, np.array([0, 1]), np.array([1, 2]), np.arange(3) == 0, 2, [])
    weights = np.array([2.0 + 1j, 0.25 - 2j])
    matrix = pat.assemble(weights)
    loads = np.array([[0, 0], [1, 0], [-1, 1j]])
    inverse = return_linear.seeded_preview_inverse(pat, matrix, weights, ScaledLU(matrix), False)
    monkeypatch.setattr(return_linear, "gmres", lambda a, b, **kw: (np.zeros_like(b), info))
    actual = inverse(loads)
    np.testing.assert_allclose(actual, np.linalg.solve(matrix.toarray(), loads), atol=1e-12)
    np.testing.assert_allclose(matrix @ actual, loads, atol=1e-12)
    monkeypatch.setattr(ScaledLU, "solve", lambda self, b: np.zeros_like(b))
    with pytest.raises(RebuildRequiredError, match="residual"):
        inverse(loads)


def test_seeded_branch_rejects_unbalanced_floating_current():
    from eprjphys.solvers.return_linear import seeded_preview_inverse

    # The projected system is solvable even though a net current injected into
    # the floating pair cannot return to the reference node.
    pat = ReturnPattern(3, np.array([1]), np.array([2]), np.arange(3) == 0, 1, [])
    weights = np.array([1.0 + 1j])
    matrix = pat.assemble(weights)
    seed = ScaledLU(pat.project(matrix, weights))
    inverse = seeded_preview_inverse(pat, matrix, weights, seed, False)
    balanced = np.array([0, 1, -1], complex)
    np.testing.assert_allclose(matrix @ inverse(balanced), balanced, atol=1e-12)
    with pytest.raises(RebuildRequiredError, match="residual"):
        inverse(np.array([0, 1, 0], complex))


def test_resonance_refinement_finds_unsampled_high_q_peak():
    resonance = 1.137e7
    f = [0, 4e6, 9e6, 16e6, 30e6]
    for _ in range(6):
        ratio = np.maximum(f, 1) / resonance
        z = 1 / (0.001 + 1j * (ratio - 1 / ratio))
        f.extend(peak_samples(f, z[:, None], 2))
    assert min(abs(x / resonance - 1) for x in f) < 1e-4


@pytest.mark.parametrize(
    "loop, peak, anti",
    [
        ([1j, 2j, 3j, 4j], 4, None),  # inductive endpoint
        ([-10j, -2j, 2j, 5j], 1, None),  # low-frequency capacitive endpoint
        ([1j, 3j, 2j, 4j], 4, None),  # local maximum without a phase reversal
        ([1j, 2, 2, -1j], 3, None),  # unresolved plateau
        ([1j, 4, -1j, 6j], 4, 2),  # resonance and band maximum differ
        ([1j, 5, -1j, 2j, 6, -1j], 5, 5),  # select largest supported resonance
    ],
)
def test_impedance_band_maximum_and_antiresonance_are_independent(loop, peak, anti):
    # Ignore the DC point for both the AC maximum and resonance bracketing.
    z = np.array([100, *loop], complex)
    assert gnd._impedance_peaks(np.arange(len(z)) * 1e6, z) == (peak, anti)


def test_reduced_scan_matches_fresh_lu_at_every_frequency():
    board, cfg = (
        board_case(),
        replace(
            scan_config(),
            n_points=33,
            dx_mm=0.5,
            sweep_solver="krylov",
            f_min_hz=1e-4,
            max_refinement_points=6,
        ),
    )
    cfg.aggressors.append(
        replace(cfg.aggressors[0], port_id="m", layer="Top", trace_path_mm=((3, 2), (12, 6)))
    )
    reduced = gnd.solve_gnd_return_noise_scan(board, cfg)
    assert reduced.summary["balance_passed"] and reduced.summary["max_leakage_a_per_amp"] == 0
    assert reduced.summary["reduced_points"] > 20
    assert 1 <= len(reduced.summary["anchor_frequencies_hz"]) <= 4
    assert reduced.frequencies_hz == sorted(set(reduced.frequencies_hz))
    assert 0 < reduced.summary["refinement_points"] <= 6
    setup = gnd._prepare_scan(board, cfg)
    mesh = setup.mesh
    pat = gnd._build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
    sweep = KrylovSweep(pat)
    args = setup.agg_gnd_nodes, setup.agg_cav_nodes, setup.trace_stencils, cfg
    for f in reduced.frequencies_hz[1:]:
        exact = gnd._assemble_and_solve_frequency(mesh, f, *args, pattern=pat)
        trial = gnd._assemble_and_solve_frequency(mesh, f, *args, pattern=pat, sweep=sweep)
        assert trial[-2] < 1e-8
        for actual, expected in zip(trial[:6], exact[:6], strict=True):
            np.testing.assert_allclose(actual, expected, atol=3e-8, rtol=2e-6)


def test_trace_and_fringe_patch_agree_with_rerasterization(monkeypatch):
    board = board_case()
    board.outline = BoardOutline(((0, 0), (16, 0), (16, 8), (0, 8), (0, 0)))
    trace = TraceSegment("GND", "Top", (3.5, 2.5), (12.5, 2.5), 0.25)
    board.traces = [trace]

    def pour(x1, x2):
        return CopperPolygon("GND", "Top", ((x1, 1), (x2, 1), (x2, 6), (x1, 6), (x1, 1)))

    board.polygons = [pour(0, 4), pour(12, 16), board.polygons[1]]
    cfg = replace(scan_config(), include_plane_capacitance=False, include_decaps=False)
    grid = BoardDiscretization(board, 1)
    dc = DcViaStudy(dc_model(board, grid), "GND")
    ac = ReturnStudy(board, 1.7e6, cfg, discretization=grid)
    cells = [CopperCellEdit("Top", x, 3.5) for x in (6.5, 7.5, 8.5)]
    updated = replace(
        board,
        traces=[replace(trace, width_mm=0.55)],
        polygons=board.polygons
        + [CopperPolygon("GND", "Top", ((6, 3), (9, 3), (9, 4), (6, 4), (6, 3)))],
    )
    other = BoardDiscretization(updated, 1)
    full = dc_model(updated, other).solve_with_temperature()
    ref = ReturnStudy(updated, 1.7e6, cfg, discretization=other).preview()
    monkeypatch.setattr("eprjphys.solvers.field_operator.splu", lambda *a: pytest.fail("LU"))
    monkeypatch.setattr("eprjphys.solvers.return_linear.splu", lambda *a: pytest.fail("LU"))
    for _ in range(2):
        trial = dc.preview(trace_widths_mm={trace: 0.55}, copper_cells=cells)
        assert trial.updated_drop_mv == pytest.approx(full.max_ir_drop_v * 1e3, rel=1e-7)
        assert trial.updated_loss_w == pytest.approx(full.joule_power_w, rel=1e-7)
        estimate = ac.preview(trace_widths_mm={trace: 0.55}, copper_cells=cells)
        np.testing.assert_allclose(estimate.updated_loop_ohm, ref.baseline_loop_ohm, rtol=1e-8)
        np.testing.assert_allclose(
            estimate.updated_transfer_ohm, ref.baseline_transfer_ohm, rtol=1e-8
        )
    assert dc.preview().saved_mv == 0


def test_rl_crossing_single_uniform_sheet():
    board = board_case()
    board.polygons = board.polygons[:1]
    board.vias.clear()
    cfg = replace(
        scan_config(),
        include_skin_effect=False,
        include_plane_capacitance=False,
        include_decaps=False,
        decaps=[],
        f_min_hz=1e-9,
        f_max_hz=1e8,
        n_points=15,
        sweep_solver="krylov",
        max_refinement_points=0,
    )
    cfg.aggressors[0].layer = "Top"
    mesh = gnd._prepare_scan(board, cfg).mesh
    r = gnd.copper_resistivity(cfg.ambient_temp_c) / mesh.layer_thicknesses_m[0]
    expected = r / (2 * np.pi * gnd.MU_0 * mesh.layer_h_eff_m[0])
    result = gnd.solve_gnd_return_noise_scan(board, cfg)
    assert result.summary["max_leakage_a_per_amp"] == 0
    assert result.markers["rl_crossover_hz"] == pytest.approx(expected, rel=1e-8)
    assert result.markers["impedance_peak_index"] == len(result.frequencies_hz) - 1
    assert result.markers["impedance_peak_hz"] == cfg.f_max_hz
    assert result.summary["gnd_impedance_peak_mhz"] == 100.0
    assert result.markers["antiresonance_index"] is None
    assert result.summary["gnd_peak_resonance_mhz"] is None
    assert result.summary["z_antiresonance_mohm"] is None
    assert all(
        "谐振" not in row["label"] for row in result.spatial_profile_curves["voltage_mv_series"]
    )
    cropped = gnd.solve_gnd_return_noise_scan(board, replace(cfg, f_max_hz=expected / 5))
    assert cropped.markers["rl_crossover_hz"] is None


@pytest.mark.parametrize("count", [6, 70])
def test_complex_correction_with_real_seed(count):
    a = np.diag(np.arange(1, 9, dtype=float))
    rhs = np.eye(8, 2)
    response = BranchResponse(csc_matrix(a), rhs)
    u = np.arange(count) % 8
    v = (u + 1) % 8
    d = np.full(count, 0.01 + 0.025j)
    incidence = (np.eye(8)[u] - np.eye(8)[v]).T
    expected = np.linalg.solve(a + (incidence * d) @ incidence.T, rhs)
    x, residual = response.evaluate(u, v, d)
    np.testing.assert_allclose(x, expected, rtol=1e-8, atol=1e-11)
    assert residual < 1e-8


def test_ordered_port_extraction_matches_fresh_complex_lu():
    from scipy.sparse import diags
    from scipy.sparse.linalg import splu

    from eprjphys.solvers.return_linear import local_inverse

    n = 4096
    band = -np.ones(n - 1) * (1 + 0.01j)
    band[127::128] = 0
    a = diags([band, 3 + 0.3j + np.arange(n) / n, band], [-1, 0, 1], format="csc")
    rhs = np.zeros((n, 2), complex)
    rhs[400, 0] = 1
    rhs[403, 1] = 1j
    inverse = local_inverse(a)
    ids = np.arange(390, 415)
    ports = csc_matrix((np.ones(len(ids)), (ids, np.arange(len(ids)))), shape=(n, len(ids)))
    assert inverse.port_matrix(ports) is not None
    edits = np.linspace(0.01, 0.2, len(ids)) * (1 - 0.1j)
    dy = np.zeros(n, complex)
    dy[ids] = edits
    exact = splu(a + diags(dy, format="csc")).solve(rhs)
    trial, residual = BranchResponse(a, rhs, inverse=inverse).evaluate(
        ids, np.full_like(ids, -1), edits
    )
    np.testing.assert_allclose(trial, exact, atol=1e-12)
    assert residual < 1e-10
