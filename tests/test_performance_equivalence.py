"""Equivalence checks for the cached and vectorized analysis paths."""

import gc
import weakref
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.core.envelope import EnvelopeError, canonical_json
from eprjphys.core.payload import quantize_float, quantize_grid
from eprjphys.orchestration.board_cache import compute_board_revision_fingerprint
from eprjphys.solvers import xs_field_2d as field
from eprjphys.solvers.si_line_rlgc import _solve_ports
from eprjphys.vcs.archive import extract_board_snapshot

MINI = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"


def test_canonical_numeric_semantics():
    assert canonical_json({"v": [-0.0, "-0.0"]}) == '{"v":[0.0,"-0.0"]}'
    for invalid in ([{1: "value"}], {"x": np.inf}):
        with pytest.raises(EnvelopeError):
            canonical_json(invalid)
    grid = np.array([[2.675, -0.0, np.inf, 1.005], [-0.005, 0.005, np.nan, 1e18]])
    assert quantize_grid(grid, 2, flatten=True) == [quantize_float(x, 2) for x in grid.flat]


def test_snapshot_reuse_and_mutation():
    board = load_board(MINI)
    assert extract_board_snapshot(MINI, board=board) == extract_board_snapshot(MINI)
    before = compute_board_revision_fingerprint(board)
    board.traces[0] = replace(board.traces[0], width_mm=0.654321)
    assert compute_board_revision_fingerprint(board) != before
    ref = weakref.ref(board)
    del board
    gc.collect()
    assert ref() is None


@pytest.mark.parametrize("gap", [None, 0.15, 0.35])
def test_fvm_preconditioner_matches_direct_solve(monkeypatch, gap):
    xs = field.CrossSection2D(0.18, 0.16, gap_mm=gap)
    x, z = field._mesh(xs, 20, "fvm")
    actual = field._solve(xs, x, z, "fvm", True)

    def direct(k, rhs, *_):
        return field.spsolve(k.tocsc(), rhs).reshape(rhs.shape)

    monkeypatch.setattr(field, "_pcg_dielectric", direct)
    expected = field._solve(xs, x, z, "fvm", True)
    for a, b in zip(actual, expected, strict=True):
        assert np.linalg.norm(np.subtract(a, b)) < 1e-4 * np.linalg.norm(b)


def test_complex_ports():
    rng = np.random.default_rng(30)
    a = rng.normal(size=(320, 2, 2)) + 1j * rng.normal(size=(320, 2, 2))
    b = np.eye(2)
    np.testing.assert_allclose(_solve_ports(a, b), np.linalg.solve(a, b), atol=1e-12)
    with pytest.raises(np.linalg.LinAlgError):
        _solve_ports(np.zeros_like(a), b)
