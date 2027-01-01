"""Return-path acceleration, verified repairs, switcher crosstalk, and 2D cross-section
energy agreement tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.sparse import csc_matrix

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    KeepoutRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.patching.generator import (
    PatchConstraints,
    generate_additive_patches,
    verify_patch_clearance,
)
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.pipeline import load_board_cached
from eprjphys.server.http_bridge import _reconstruct_return_path_crossings, _return_violations
from eprjphys.solvers import (
    BoardDiscretization,
    CopperCellEdit,
    DcViaStudy,
    RebuildRequiredError,
    ReturnStudy,
)
from eprjphys.solvers import gnd_return as gnd
from eprjphys.solvers.field_operator import BranchResponse
from eprjphys.solvers.peec_25d import cross_section, mutual_h, rectangular_self_h
from eprjphys.solvers.plugin_contract import serialize_solver_result
from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern, ScaledLU, peak_samples
from eprjphys.solvers.switcher_noise import Switcher, solve_crosstalk, spectrum
from eprjphys.solvers.xs_field_2d import C, CrossSection2D, solve_cross_section
from helpers.board_builders import board_case
from helpers.solver_fixtures import dc_model, scan_config

# ===========================================================================
# Source: test_return_acceleration.py
# ===========================================================================


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
def test_resonance_refinement_finds_unsampled_high_q_peak():
    resonance = 1.137e7
    f = [0, 4e6, 9e6, 16e6, 30e6]
    for _ in range(6):
        ratio = np.maximum(f, 1) / resonance
        z = 1 / (0.001 + 1j * (ratio - 1 / ratio))
        f.extend(peak_samples(f, z[:, None], 2))
    assert min(abs(x / resonance - 1) for x in f) < 1e-4


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


@pytest.mark.numerical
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


# ===========================================================================
# Source: test_verified_return_repairs.py
# ===========================================================================


def _board(*xs):
    box = ((0, 0), (24, 0), (24, 12), (0, 12))
    layers = ("Top", "Bottom")
    return BoardGeometry(
        "returns",
        stackup=[StackupLayer(name, i, "copper", 35e-6) for i, name in enumerate(layers)],
        outline=BoardOutline(box),
        polygons=[CopperPolygon("GND", layer, box) for layer in layers],
        vias=[Via("USB_DP", x, 6, 0.3, 0.6, *layers) for x in xs],
    )


@pytest.mark.integration
@pytest.mark.numerical
@pytest.mark.integration
def test_one_via_can_fix_two_transitions_but_not_an_adjacent_void():
    board = _board(5, 7, 17)
    cr = scan_return_geometry(board).crossings
    assert len(cr) == 3
    void = replace(cr[0], kind=ReturnPathIssueKind.ANTIPAD_VOID)
    crossings = [*cr, void]
    result = generate_additive_patches(board, return_path_crossings=crossings)
    assert len(result.patches) == 2
    assert len(result.patches[0].params["resolved_finding_ids"]) == 2
    assert set(result.return_fixes()) == {c.finding_id for c in cr}
    assert all(p.params["dual_layer_copper"] for p in result.patches)
    assert not result.downgrade_advice

    # Each action must work on the original board without any other selection.
    for patch in result.patches:
        trial, info = apply_patches_to_geometry(board, [patch])
        assert not info.skipped_patches and verify_patch_clearance(board, patch)[0]
        remaining = {c.finding_id for c in scan_return_geometry(trial).crossings}
        assert set(result.return_fixes()) - remaining == set(patch.params["resolved_finding_ids"])
    batch, _ = apply_patches_to_geometry(board, result.patches)
    assert not scan_return_geometry(batch).crossings
    assert len(board.vias) == 3

    # Even an identical centre and signal cannot link two different issue kinds.
    rows = _return_violations(crossings, result)
    assert rows[-1]["fix_patch_ids"] == []
    assert rows[-1]["stitch_via_mil"] is None
    assert not (rows[-1]["fix_suggestion"] or rows[-1]["fix_steps"])
    assert all(len(row["fix_patch_ids"]) == 1 for row in rows[:-1])
    worker = _reconstruct_return_path_crossings(serialize_solver_result(crossings))
    limited = generate_additive_patches(
        board,
        return_path_crossings=worker[::-1],
        constraints=PatchConstraints(max_patches_per_kind=1),
    )
    assert limited.patches == result.patches[:1]
    assert sum(bool(row["fix_patch_ids"]) for row in _return_violations(worker, limited)) == 2


@pytest.mark.integration
@pytest.mark.numerical
@pytest.mark.integration
@pytest.mark.parametrize("case", ["single", "duplicate", "isolated", "keepout", "edge", "spacing"])
def test_blocked_or_ineffective_sites_have_no_action_or_fallback(case):
    board = _board(6)
    base_cr = scan_return_geometry(_board(6)).crossings
    cfg = PatchConstraints()
    if case == "single":
        board.polygons.pop(0)
    elif case == "duplicate":
        board.polygons[0] = board.polygons[1]
    elif case == "isolated":
        # Copper exists beyond the void but no path reaches the signal annulus.
        hole = ((2.0, 2.0), (10.0, 2.0), (10.0, 10.0), (2.0, 10.0))
        board.polygons[0] = replace(board.polygons[0], holes_mm=(hole,))
    elif case == "keepout":
        board.keepouts = [KeepoutRegion("ALL", board.outline.exterior_mm)]
    elif case == "edge":
        cfg = PatchConstraints(board_edge_clearance_mm=6.0)
    elif case == "spacing":
        board.design_rules = BoardDesignRules(hole_clearance_mm=3.5)
    cr = scan_return_geometry(board).crossings
    if case == "keepout":
        assert cr == []
        cr = base_cr
    else:
        assert len(cr) == 1
    result = generate_additive_patches(board, return_path_crossings=cr, constraints=cfg)
    assert not result.patches and not result.downgrade_advice
    (row,) = _return_violations(cr, result)
    assert not row["fix_native"] and row["fix_patch_ids"] == []
    assert row["stitch_via_mil"] is None
    assert row["fix_steps"] == [] and not row["fix_suggestion"]


@pytest.mark.numerical
def test_nearby_dual_contact_across_a_slot_cannot_fix_a_transition():
    board = _board(6)
    # Only the area to the right of the signal is available for placement.
    board.keepouts = [KeepoutRegion("ALL", ((0, 0), (6.65, 0), (6.65, 12), (0, 12)))]
    cr = scan_return_geometry(board).crossings
    (patch,) = generate_additive_patches(board, return_path_crossings=cr).patches
    assert 6.9 < patch.params["x_mm"] < 8.5

    # The same site still touches both layers, but the detour on Top is too long.
    slot = ((6.5, 2), (6.9, 2), (6.9, 10), (6.5, 10))
    board.polygons[0] = replace(board.polygons[0], holes_mm=(slot,))
    trial, _ = apply_patches_to_geometry(board, [patch])
    (remaining,) = scan_return_geometry(trial).crossings
    assert remaining.finding_id == cr[0].finding_id
    result = generate_additive_patches(board, return_path_crossings=cr)
    assert not result.patches and not result.downgrade_advice


@pytest.mark.numerical
def test_detector_limit_and_manufacturing_rules_are_respected():
    board = _board(6)
    board.design_rules = BoardDesignRules(
        min_via_pad_mm=0.72, min_via_drill_mm=0.36, min_clearance_mm=0.24
    )
    cr = scan_return_geometry(board, max_transition_via_dist_mm=0.3).crossings
    assert cr
    assert not generate_additive_patches(board, return_path_crossings=cr).patches
    normal = scan_return_geometry(board).crossings
    (patch,) = generate_additive_patches(board, return_path_crossings=normal).patches
    assert patch.params["pad_mm"] >= 0.72
    assert patch.params["drill_mm"] >= 0.36
    assert verify_patch_clearance(board, patch, PatchConstraints(clearance_mm=0.24))[0]
    # Replaying a stale finding against the repaired geometry is a no-op.
    after, _ = apply_patches_to_geometry(board, [patch])
    assert not generate_additive_patches(after, return_path_crossings=normal).patches


@pytest.mark.numerical
def test_ac_gain_on_a_split_is_not_a_geometry_repair():
    board = _board(6)
    (transition,) = scan_return_geometry(board).crossings
    # A successful impedance trial still leaves the missing reference footprint.
    field = {"status": "compared", "before": {"loop_mohm": 2}, "after": {"loop_mohm": 1}}
    split = replace(transition, kind=ReturnPathIssueKind.SPLIT_CROSSING, field_result=field)
    result = generate_additive_patches(board, return_path_crossings=[split])
    assert not result.patches and not result.downgrade_advice
    (row,) = result.compact_return_crossings([split])
    assert row["suggested_stitching_via_mm"] is None
    assert row["local_return"] == {"status": "baseline_only", "before": field["before"]}
    assert split.field_result["after"] == {"loop_mohm": 1}


# ===========================================================================
# Source: test_switcher_crosstalk.py
# ===========================================================================


@pytest.mark.numerical
def test_parallel_strip_and_microstrip():
    a = np.zeros(3)
    b = np.array([0.01, 0, 0])
    shift = np.array([0, 0.001, 0])
    exact = 2e-7 * (0.01 * np.arcsinh(10) - np.hypot(0.01, 0.001) + 0.001)
    assert mutual_h(a, b, a + shift, b + shift) == pytest.approx(exact, rel=1e-10)
    assert rectangular_self_h(0.01, 0.001, 35e-6) == pytest.approx(7e-9, rel=0.02)
    assert cross_section(0.2, 0.1, 4)["z0_ohm"] == pytest.approx(51.0, rel=0.02)


@pytest.mark.numerical
def test_pec_images_orientation_reciprocity_and_distance():
    from eprjphys.solvers.peec_25d import parallel_mutual_h, rectangular_mutual_h

    length, height, spacing = 0.01, 0.0002, 0.0007
    a = np.array([0, 0, height])
    b = a + [length, 0, 0]
    c, d = a + [0, spacing, 0], b + [0, spacing, 0]
    expected = parallel_mutual_h(length, spacing) - parallel_mutual_h(
        length, np.hypot(spacing, 2 * height)
    )
    for ends in [(a, b, c, d), (c, d, a, b), (d, c, b, a)]:
        assert mutual_h(*ends, plane_z_m=0) == pytest.approx(expected, rel=1e-10)
    b, d = a + [0, 0, height], c + [0, 0, height]
    assert mutual_h(a, b, c, d, plane_z_m=0) > mutual_h(a, b, c, d) > 0
    with pytest.raises(ValueError, match="half-spaces"):
        mutual_h(a, b, c, d, plane_z_m=1.5 * height)

    bar = (length, 0.0005, 35e-6)
    near = rectangular_self_h(*bar, plane_distance_m=height)
    far = rectangular_self_h(*bar, plane_distance_m=10 * height)
    assert 0 < near < far < rectangular_self_h(*bar)
    assert rectangular_mutual_h(*bar, *bar, 0, 0, 0, image_depth_m=2 * height) == pytest.approx(
        near, rel=1e-6
    )


@pytest.mark.numerical
def test_plane_requires_coverage_and_honours_termination_aliases():
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, TraceSegment

    board = BoardGeometry(
        "parallel",
        stackup=[
            StackupLayer("S", 0, "copper", 35e-6),
            StackupLayer("D", 1, "dielectric", 0.20e-3, permittivity=4.2),
            StackupLayer("G", 2, "copper", 35e-6),
        ],
    )
    outline = ((0, 0), (20, 0), (20, 16), (0, 16))
    board.polygons = [CopperPolygon("GND", "G", outline)]
    for y, net in [(10, "VIN"), (11.5, "GND"), (8.5, "SW"), (7, "CLK")]:
        width = 0.25 if net == "CLK" else 0.8
        board.traces.append(TraceSegment(net, "S", (5, y), (15, y), width))
        for ref, x in [("C", 5), ("U", 15)]:
            board.pads.append(Pad(ref, net, net, "S", x, y, 0.8, 0.8))
    source = dict(
        net="SW",
        hot_loops=[dict(net="VIN", start="C", end="U"), dict(net="GND", start="U", end="C")],
    )

    def solve(dx=0.25, images=True, **options):
        cfg = dict(
            switchers=[dict(source, plane_images=images)],
            victims=["CLK"],
            harmonics=8,
            dx_mm=dx,
            receivers={"CLK": options},
        )
        return solve_crosstalk(board, cfg)["sources"][0]

    result = solve(driver_ohm=50, receiver_ohm=50, receiver_pf=0)
    info = result["source"]
    assert info["loop_model"] == "rectangular_bars"
    assert info["loop_reference_layer"] == "G"
    assert info["loop_nh"] == pytest.approx(3.87, rel=0.01)
    assert info["loop_nh"] == pytest.approx(info["loop_free_space_nh"] + info["loop_image_nh"])
    assert solve(dx=0.5)["source"]["loop_nh"] == pytest.approx(info["loop_nh"])
    assert (
        result["victims"]
        == solve(high_ohm=50, low_ohm=50, termination_ohm=50, input_pf=0)["victims"]
    )
    assert solve(images=False)["source"]["loop_nh"] == pytest.approx(info["loop_free_space_nh"])
    # The slot lies away from every segment midpoint.
    hole = ((6, 8), (7, 8), (7, 13), (6, 13))
    board.polygons = [CopperPolygon("GND", "G", outline, (hole,))]
    split = solve()["source"]
    assert split["loop_reference_layer"] is None
    assert split["loop_nh"] == pytest.approx(info["loop_free_space_nh"])
    with pytest.raises(ValueError, match="positive"):
        solve(driver_ohm=0)


@pytest.mark.numerical
def test_switch_net_spanning_a_plane_uses_each_segments_own_side():
    from shapely.geometry import LineString

    from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
    from eprjphys.solvers.mesh_25d import _board_layer_z_positions_mm
    from eprjphys.solvers.switcher_noise import _ground_planes, _line_params

    layers = [
        StackupLayer("F", 0, "copper", 35e-6),
        StackupLayer("prepreg", 1, "dielectric", 0.2e-3),
        StackupLayer("G", 2, "copper", 35e-6),
        StackupLayer("core", 3, "dielectric", 0.2e-3),
        StackupLayer("B", 4, "copper", 35e-6),
    ]
    plane = CopperPolygon("GND", "G", ((-5, -5), (15, -5), (15, 5), (-5, 5)))
    victim = TraceSegment("DATA", "F", (0, 0), (10, 0), 0.2)
    front = TraceSegment("SW", "F", (0, 2), (10, 2), 0.4)
    back = TraceSegment("SW", "B", (0, 1), (10, 1), 0.4)

    def magnetic(*traces):
        board = BoardGeometry("mixed", stackup=layers, traces=[victim, *traces], polygons=[plane])
        z = _board_layer_z_positions_mm(board)
        lines = [(LineString([t.start_mm, t.end_mm]), z[t.layer], t.width_mm) for t in traces]
        s = 2j * np.pi * np.array([1e6, 1e9])
        planes = _ground_planes(board, z)
        return _line_params(
            board, victim, lines, z, Switcher("SW"), s, None, None, None, {}, planes
        )[3]

    np.testing.assert_allclose(magnetic(front, back), magnetic(front) + magnetic(back), atol=1e-19)
    assert abs(magnetic(back)[-1]) < 1e-4 * abs(magnetic(front)[-1])


@pytest.mark.numerical
def test_recovery_and_interleaving():
    _, v, hot, coil, info = spectrum(Switcher("SW", phases=3, qrr_nc=4, dead_ns=100), 20)
    assert info["fall_damping"] > info["hard_damping"]
    assert info["recovery_peak_a"] == 2
    for wave in (v, hot, coil):
        assert np.all(wave[np.arange(1, 21) % 3 != 0] == 0)


@pytest.fixture(scope="module")
def demo_board():
    return load_board_cached(Path("src/eprjphys/demo/eprjphys_demo.epro2"))


@pytest.mark.integration
def test_receiver_reciprocity(demo_board):
    b = demo_board
    data = solve_crosstalk(b, {"harmonics": 20, "receivers": {"USB_DP": {"family": "open_drain"}}})
    victims = data["sources"][0]["victims"]
    assert victims
    for v in victims:
        for state in ("high", "low"):
            for bw in ("full", "scope"):
                wave = v[state][bw]
                assert sum(wave["segment_mv"]) == pytest.approx(wave["peak_mv"], abs=1e-9)


@pytest.mark.numerical
def test_directed_hot_loop_and_ground_voltage():
    from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment

    board = BoardGeometry("loop", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    for y, net in enumerate(["VIN", "GND", "SW", "RESET"]):
        board.traces.append(TraceSegment(net, "Top", (0, y), (5, y), 0.4))
        for ref, x in [("C", 0), ("U", 5)]:
            board.pads.append(Pad(ref, str(y), net, "Top", x, y, 0.4, 0.4))
    source = {
        "net": "SW",
        "hot_loops": [dict(net="VIN", start="C", end="U"), dict(net="GND", start="U", end="C")],
    }
    data = solve_crosstalk(
        board, dict(switchers=[source], victims=["RESET"], harmonics=8, dx_mm=0.25)
    )
    row = data["sources"][0]
    assert row["source"]["loop_ohm"] > 0
    assert row["source"]["loop_nh"] > 0
    assert np.isfinite(row["field"]["h_a_m"]).all()
    assert np.isfinite(row["victims"][0]["high"]["scope"]["peak_mv"])


@pytest.mark.numerical
def test_rectangular_mutual_against_parallel_filament_quadrature():
    from eprjphys.solvers.peec_25d import parallel_mutual_h, rectangular_mutual_h

    left = (0.01, 0.001, 35e-6)
    right = (0.008, 0.0006, 18e-6)
    offset = 0.0003
    horizontal = 0.0015
    vertical = 0.0004
    roots, weights = np.polynomial.legendre.leggauss(10)
    u, v, w, t = np.ix_(roots, roots, roots, roots)
    distance = np.hypot(
        horizontal + (v * right[1] - u * left[1]) / 2, vertical + (t * right[2] - w * left[2]) / 2
    )
    exact = parallel_mutual_h(left[0], distance, right[0], offset)
    for _ in range(4):
        exact = exact @ (weights / 2)
    actual = rectangular_mutual_h(*left, *right, offset, horizontal, vertical)
    assert actual == pytest.approx(exact, rel=1e-5, abs=1e-16)
    assert rectangular_mutual_h(*right, *left, -offset, horizontal, vertical) == pytest.approx(
        actual, rel=1e-6, abs=1e-16
    )
    assert rectangular_mutual_h(*left, *left, 0, 0, 0) == pytest.approx(
        rectangular_self_h(*left), rel=1e-6, abs=1e-16
    )


@pytest.mark.numerical
def test_same_xy_requires_a_receiver_via():
    from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment, Via

    board = BoardGeometry(
        "crossover",
        stackup=[
            StackupLayer("T", 0, "copper", 35e-6),
            StackupLayer("FR", 1, "dielectric", 0.2e-3),
            StackupLayer("B", 2, "copper", 35e-6),
        ],
    )
    board.traces = [
        TraceSegment("SW", "T", (0, 0), (4, 0), 0.3),
        TraceSegment("CLK", "T", (0, 1), (2, 1), 0.2),
        TraceSegment("CLK", "B", (2, 1), (4, 1), 0.2),
    ]
    options = dict(switchers=[dict(net="SW")], victims=["CLK"], harmonics=5)
    assert not solve_crosstalk(board, options)["sources"][0]["victims"][0]["connected"]
    board.vias.append(Via("CLK", 2, 1, 0.2, 0.4, "T", "B"))
    assert solve_crosstalk(board, options)["sources"][0]["victims"][0]["connected"]


@pytest.mark.numerical
def test_switcher_spatial_index_matches_exhaustive_3d_scan():
    from shapely.geometry import LineString

    from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
    from eprjphys.solvers.switcher_noise import _NoiseIndex, _scan

    layers = [
        StackupLayer("F", 0, "copper", 35e-6),
        StackupLayer("core", 1, "dielectric", 1.6e-3),
        StackupLayer("B", 2, "copper", 35e-6),
    ]
    probes = [
        TraceSegment("DATA", "F", (0, 0), (4, 0), 0.1),
        TraceSegment("CLK", "F", (0, 1), (4, 1), 0.2),
        TraceSegment("DATA", "B", (1, 1), (4, 1), 0.12),
        TraceSegment("SENSE", "F", (8, 1), (9, 1), 0.18),
    ]
    traces = [
        TraceSegment("SW", "B", (0, 0), (4, 0), 0.2),
        TraceSegment("SW", "F", (0, 0.5), (4, 0.5), 0.2),
        *probes,
    ]
    patch = CopperPolygon("SW", "F", ((7, 0), (10, 0), (10, 2), (7, 2)))
    index = _NoiseIndex(BoardGeometry("scan", stackup=layers, traces=traces, polygons=[patch]))
    for src, excluded in [(Switcher("SW"), {"CLK"}), (Switcher("SW", vin_v=12), set())]:
        expected = {}
        for t in probes:
            line = LineString([t.start_mm, t.end_mm])
            dist = min(
                np.hypot(line.distance(g), index.z[t.layer] - z) for g, z, _ in index.lines("SW")
            )
            if dist <= 0.5 and t.net not in excluded:
                score = np.log1p((0.4 / max(dist, t.width_mm)) ** 2) / np.log1p(
                    (0.8 / t.width_mm) ** 2
                )
                expected[t.net] = (
                    expected.get(t.net, 0) + line.length * score * src.vin_v / src.rise_ns
                )
        order, scores = _scan(index, src, 0.5, excluded)
        assert scores == expected
        assert order == sorted(expected, key=expected.get, reverse=True)


@pytest.mark.numerical
def test_switcher_reuses_only_identical_sections_and_drive_states(monkeypatch):
    from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
    from eprjphys.solvers import switcher_noise as noise

    board = BoardGeometry(
        "reuse",
        stackup=[StackupLayer("F", 0, "copper", 35e-6)],
        traces=[
            TraceSegment("SW", "F", (0, 0), (4, 0), 0.2),
            TraceSegment("RX", "F", (0, 1), (2, 1), 0.1),
            TraceSegment("RX", "F", (2, 1), (4, 1), 0.1),
        ],
    )
    sections, solves = [], []
    real_solve = np.linalg.solve

    def section(*args):
        sections.append(args)
        return cross_section(*args)

    def solve(*args):
        solves.append(1)
        return real_solve(*args)

    monkeypatch.setattr(noise, "cross_section", section)
    monkeypatch.setattr(np.linalg, "solve", solve)
    cfg = dict(switchers=[dict(net="SW")], victims=["RX"], harmonics=8)
    for family, expected in (("cmos", 8), ("open_drain", 16)):
        sections.clear()
        solves.clear()
        result = solve_crosstalk(board, {**cfg, "receivers": {"RX": {"family": family}}})
        victim = result["sources"][0]["victims"][0]
        assert len(sections) == 1
        assert len(solves) == expected
        assert len(victim["high"]["full"]["spectrum_mv"][0]) == 8
        if family == "cmos":
            assert victim["high"]["full"]["waves_mv"] == victim["low"]["full"]["waves_mv"]
        else:
            assert victim["high"]["full"]["waves_mv"] != victim["low"]["full"]["waves_mv"]


# ===========================================================================
# Source: test_xs_field_2d.py
# ===========================================================================


@pytest.mark.analytical
@pytest.mark.parametrize(
    "xs",
    [
        CrossSection2D(0.25, 0.18),
        CrossSection2D(0.2, 0.17, upper_h_mm=0.17),
        CrossSection2D(0.24, 0.16, gap_mm=0.11),
    ],
)
def test_cross_section_energy_and_p2_agreement(xs, tmp_path):
    fv = solve_cross_section(xs, backend="fvm", resolution=7, fields=True, cache_dir=tmp_path)
    assert fv == solve_cross_section(
        xs, backend="fvm", resolution=7, fields=True, cache_dir=tmp_path
    )
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert np.linalg.eigvalsh(fv["c_f_m"]).min() > 0
    assert np.allclose(np.array(fv["l_h_m"]) @ fv["c0_f_m"] * C**2, np.eye(len(xs.conductors())))
    assert np.min(fv["fields"]["phi_v"]) >= -1e-9
    if xs.upper_h_mm:
        assert fv["eps_eff"] == pytest.approx(xs.er)
    if xs.gap_mm:
        assert fv["z_odd_ohm"] < fv["z_even_ohm"]
    pytest.importorskip("skfem")
    fem = solve_cross_section(xs, backend="fem", resolution=5, cache_dir=tmp_path, cache_size=1)
    for key in ("z0_ohm", "z_diff_ohm"):
        if key in fv:
            assert fv[key] == pytest.approx(fem[key], rel=0.01)
    assert len(list(tmp_path.glob("*.json"))) == 1


@pytest.mark.analytical
def test_coplanar_and_cutout():
    xs = CrossSection2D(0.2, 0.16)

    def z(section):
        return solve_cross_section(section, backend="fvm", resolution=7, cache_size=0)["z0_ohm"]

    values = [
        z(replace(xs, coplanar_mm=((-2, -0.1 - gap), (0.1 + gap, 2))))
        for gap in [0.05, 0.15, 0.4, 1.0]
    ]
    assert all(b > a for a, b in zip(values, values[1:], strict=False))
    assert values[-1] == pytest.approx(z(xs), rel=0.01)
    assert z(replace(xs, slots_mm=((-0.15, 0.15),))) > z(xs)


@pytest.mark.analytical
@pytest.mark.parametrize("backend", ["fvm", "fem"])
def test_coaxial_reference(backend):
    from eprjphys.solvers.xs_field_2d import EPS0, axisymmetric_capacitance

    if backend == "fem":
        pytest.importorskip("skfem")
    actual = axisymmetric_capacitance(0.25, 0.8, 3.5, backend=backend)
    exact = 2 * np.pi * EPS0 * 3.5 / np.log(0.8 / 0.25)
    assert actual == pytest.approx(exact, rel=0.001)


@pytest.mark.integration
def test_unclipped_coplanar_zone_warns_instead_of_shorting_field(tmp_path):
    from eprjphys.adapters import load_board
    from eprjphys.core.intent import PowerIntent
    from eprjphys.solvers.board_studies import run_study
    from helpers.board_builders import KICAD_2LAYER

    path = tmp_path / "zones.kicad_pcb"
    path.write_text(KICAD_2LAYER, encoding="utf8")
    result = run_study(
        load_board(path),
        PowerIntent(),
        "fabband",
        dict(fields=True, solver="field_2d", backend="fvm", compare=False),
    )
    assert result["section"]["warnings"] == ["overlapping_coplanar_pour_omitted"]
    assert "USB_DP" in result["note"]
